import type { AgentSummary } from "../hub-contract.generated";
import { shortenId, workItemName as roleName } from "../lib/format";
import { explainCode } from "../lib/status";
import type { Task, WorkItem } from "../types";
import { IconChevronDown, IconChevronRight, IconFolder } from "./Icons";
import { StatusBadge } from "./Primitives";
import "./WorkItemProgress.css";

type Item = AgentSummary["work_items"][number];
type Props = {
  task: Task;
  agent: AgentSummary;
  selectedId: string | null;
  onSelect: (id: string | null) => void;
  onWorkspace: (workspaceId: string) => void;
};

const activities = {
  developer: "正在开发", coordinator: "正在协调", reviewer: "正在审查", verifier: "正在验证", operator: "正在运维",
  deployment_planner: "正在分析部署要求",
};
const workspaceActions = {
  handoff_pending: "查看接手进度", human_owned: "继续编辑", return_pending: "查看交还进度", agent_owned: "查看交还",
};

function waitingFor(work: WorkItem, agent: AgentSummary) {
  const reasons: string[] = [];
  if (work.waiting_for.length) {
    reasons.push(`等${work.waiting_for.map(roleName).join("、")}提交候选版本`);
  } else if (work.blocked_reason) {
    reasons.push(explainCode(work.blocked_reason).title);
  }
  for (const wait of agent.waits) {
    if (wait.state !== "waiting") continue;
    if (wait.resume_blocked_reason) {
      if (agent.sessions.some(s => s.work_item_id === work.work_item_id && s.runs.some(r => r.run_id === wait.from_run_id))) {
        reasons.push("已收到结果，" + explainCode(wait.resume_blocked_reason).title);
      }
      continue;
    }
    const question = agent.messages.find(m => m.message_id === wait.operation_id);
    if (question) {
      if (question.sender_key !== work.assignment?.key) continue;
      const recipient = roleName(question.recipient_key);
      const answered = agent.messages.some(m => m.kind === "answer" && m.correlation_id === question.message_id);
      reasons.push(answered ? `${recipient}已回复，等待继续`
        : `等${recipient}回复${wait.timed_out_at ? "（已超时）" : ""}`);
    } else if (agent.sessions.some(s => s.runs.some(r =>
      r.run_id === wait.from_run_id && r.work_item_id === work.work_item_id))) {
      const id = wait.operation_id;
      reasons.push(id.startsWith("workspace-materialize-") ? "正在准备工作区代码"
        : id.startsWith("build-operation-") ? "等待构建结果"
          : id.startsWith("msg-") ? "等待开发会话回复" : "等待外部操作完成");
    }
  }
  return reasons.join(" · ");
}

type RowProps = Props & { work: WorkItem; item: Item };

function WorkItemInfo({ task, agent, work, item }: RowProps) {
  const { assignment } = work;
  const { handoff_state, owner_session_id } = item;
  const transferred = assignment?.transferred_to;
  const integration = assignment?.key === "integration";
  const owner = agent.sessions.find(s => s.session_id === owner_session_id);
  const latest = owner?.runs[0];
  const cycle = owner?.state === "paused" && latest?.reason_code === "agent_wait_cycle";
  const waiting = cycle ? explainCode("agent_wait_cycle").title : waitingFor(work, agent);
  const decision = cycle || work.blocked_reason === "rework_needs_decision" || latest?.reason_code === "agent_human_decision_required";
  const active = agent.sessions.find(s => s.work_item_id === work.work_item_id && ["running", "queued"].includes(s.state));
  let state: string = active?.state ?? work.state;
  if (!active && work.state === "running" && owner) state = waiting ? "waiting" : owner.state;
  if (handoff_state && handoff_state !== "agent_owned") state = handoff_state;
  const paths = assignment?.writable_globs ?? item.capabilities.build_candidate_mutable_paths;
  const goal = integration ? assignment.deliverable : work.goal;

  return (
    <div className="ch-work-main">
      <div className="ch-btn-group">
        <strong id={`work-title-${work.work_item_id}`}>{assignment ? roleName(assignment.key) : "单人开发"}</strong>
        {transferred ? <span className="ch-status">已移交给{roleName(transferred)}</span> : <>
          <StatusBadge value={state} label={state === "running" && active?.policy ? activities[active.policy.role] : undefined} />
          {decision && <span className="ch-status warn">待你决定</span>}
          <span className="ch-muted" title={owner_session_id ?? undefined}>
            {integration ? "由平台负责" : owner_session_id
              ? `${owner?.policy?.model_name ?? "开发会话"} · ${shortenId(owner_session_id, 5, 6)}`
              : "尚未分配开发会话"}
          </span>
        </>}
      </div>
      {goal !== task.declaration.goal && <div className="ch-work-text">{goal}</div>}
      {!transferred && waiting && <div className="ch-work-wait">{waiting}</div>}
      {!transferred && !cycle && latest?.handoff_summary && (
        <div className="ch-work-text ch-secondary">上轮进展　{latest.handoff_summary}</div>
      )}
      {!!paths?.length && <div className="ch-work-text ch-muted">
        {assignment ? "可修改" : "构建允许修改"}　<code className="ch-mono">{paths.join("、")}</code>
      </div>}
    </div>
  );
}

function WorkItemRow(props: RowProps) {
  const { task, work, item, selectedId, onSelect, onWorkspace } = props;
  const { budget, handoff_state, workspace_id } = item;
  const selected = selectedId === work.work_item_id;
  const development = work.assignment?.key !== "integration" && !work.assignment?.transferred_to;
  const canTakeOver = !task.ordinary_progress_closed && !task.cancellation && task.input_status === "valid"
    && ["draft", "active"].includes(task.state) && !["accepted", "cancelled", "failed"].includes(work.state);
  const workspaceAction = handoff_state ? workspaceActions[handoff_state]
    : canTakeOver && ["ready", "running", "submitted"].includes(work.state) ? "申请接手" : null;

  return (
    <article className="ch-work-row" aria-labelledby={`work-title-${work.work_item_id}`} data-selected={selected}>
      <WorkItemInfo {...props} />
      <div className="ch-work-side">
        <div className="ch-work-cost ch-muted ch-tabular">
          {budget.known_calculated_cost === null ? <span>计算费用 <strong>{budget.unknown_request_count ? "未知" : "暂无请求"}</strong></span>
            : <span>已知计算费用 <strong>{budget.known_calculated_cost} {budget.currency}</strong></span>}
          {budget.unknown_request_count > 0 && <span className="ch-work-wait">{budget.unknown_request_count} 笔待核对</span>}
          {budget.known_billed_cost !== null && <span>已核对账单 {budget.known_billed_cost} {budget.currency}</span>}
        </div>
        <div className="ch-btn-group">
          {workspace_id && item.materialization_operation_id && development && workspaceAction && (
            <button type="button" className="ch-btn ch-btn-sm" onClick={() => onWorkspace(workspace_id)}>
              <IconFolder size={13} />{workspaceAction}
            </button>
          )}
          <button type="button" className="ch-btn ch-btn-sm" aria-expanded={selected}
            onClick={() => onSelect(selected ? null : work.work_item_id)}>
            {selected ? <IconChevronDown size={13} /> : <IconChevronRight size={13} />}
            {selected ? "收起详情" : "查看详情"}
          </button>
        </div>
      </div>
    </article>
  );
}

export function WorkItemProgress(props: Props) {
  const { task, agent } = props;
  return (
    <section className="ch-section ch-work-progress">
      <div className="ch-section-head">
        <h3 className="ch-section-title">当前需求与分工</h3>
        {task.input_status === "needs_review" ? <span className="ch-status warn">请复核任务输入</span>
          : task.state === "waiting_input" && <span className="ch-status warn">等待你补充说明</span>}
      </div>
      <div className="ch-goal-box">{task.declaration.goal}</div>
      {agent.work_items.length === 0 && <p className="ch-muted">暂无工作项</p>}
      {agent.work_items.map(item => {
        const work = task.work_items.find(w => w.work_item_id === item.work_item_id);
        return work && <WorkItemRow key={item.work_item_id} {...props} work={work} item={item} />;
      })}
    </section>
  );
}
