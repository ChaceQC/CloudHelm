import { useState } from "react";
import type { AgentRunDetail, AgentSummary } from "../agent-contract.generated";
import { workItemName as roleName } from "../lib/format";
import { profiles } from "../lib/noteRequirements";
import type { Task, WorkAssignment, WorkItem } from "../types";
import type { CommandOutcome } from "../useHub";
import { ConfirmDialog } from "./ConfirmDialog";
import { IconChevronDown } from "./Icons";
import { ActionButton, ErrorNotice, IdChip, KeyValueGrid, StatusBadge } from "./Primitives";

type Plan = NonNullable<NonNullable<AgentRunDetail["handoff"]>["plan"]>;
type Transfer = { from_key: string; to_key: string; path: string };
type Consolidation = { target_key: string; reason: string };
type FormProps<T> = { disabledReason?: string; onSave: (value: T) => Promise<CommandOutcome> };
const manualDevelopers: Plan["developers"] = ["frontend", "backend"].map(key => ({
  key, goal: "", deliverable: "", writable_paths: [],
}));

function WorkPlanForm({ suggestion, template, currency, expanding, disabledReason, onSave }: FormProps<Plan> & {
  suggestion?: Plan; template?: Plan; currency: string; expanding: boolean;
}) {
  const choices = suggestion?.developers ?? template?.developers ?? manualDevelopers;
  const agreement = template ? "共同约定" : "接口约定";
  const [first, setFirst] = useState(0);
  const developers = [choices[first], ...choices.filter((_, index) => index !== first)];
  const showOptions = !!suggestion || expanding;
  const [paths, setPaths] = useState<Record<string, string>>(() => Object.fromEntries(
    developers.map(item => [item.key, item.writable_paths.join("\n")]),
  ));
  const [edited, setEdited] = useState(false);
  const [error, setError] = useState("");

  const submit = async (event: React.FormEvent<HTMLFormElement>) => {
    event.preventDefault();
    if (disabledReason) return;
    const fields = new FormData(event.currentTarget);
    const read = (name: string) => String(fields.get(name)).trim();
    const contract = read("contract");
    const items = developers.map(({ key }) => ({
      key, goal: read(`${key}-goal`), deliverable: read(`${key}-deliverable`),
      writable_paths: paths[key].split("\n").map(path => path.trim()).filter(Boolean),
      ...(showOptions && {
        depends_on: read(`${key}-dependencies`).split(/[,，\s]+/).filter(Boolean),
        budget_limit: read(`${key}-budget`) || null,
      }),
    }));
    if (!contract || items.some(item => !item.goal || !item.deliverable || !item.writable_paths.length)) {
      setError(`请填写${agreement}，并为每个工作项填写目标、交付物和可写文件。`);
      return;
    }
    setError("");
    const result = await onSave(suggestion && !edited ? suggestion : {
      contract, developers: items, reply_timeout_minutes: Number(read("timeout")), rework_limit: Number(read("rework")),
    });
    if (result.error) setError(result.error);
  };

  return (
    <form className="ch-disclosure-body ch-form-stack" onSubmit={submit} onChange={() => setEdited(true)}>
      {expanding ? (
        <label className="ch-field">
          <span className="ch-field-label">原开发者继续负责哪一项？</span>
          <select className="ch-select" value={choices[first].key} onChange={event => setFirst(event.target.selectedIndex)}>
            {choices.map(({ key }) => <option key={key} value={key}>{roleName(key)}</option>)}
          </select>
          <span className="ch-field-hint">
            所选工作项排在第一位，沿用原会话和工作区。请把原开发者写过的文件全部留给这一项，包括写过又撤回的文件。
          </span>
        </label>
      ) : <span className="ch-muted">确认后，各工作项共用这份约定。原工作项改为集成，等待各方交付代码。</span>}
      <label className="ch-field">
        <span className="ch-field-label">{agreement}</span>
        <textarea className="ch-textarea" name="contract" rows={3} required defaultValue={suggestion?.contract ?? template?.contract}
          placeholder={template ? "写清两项工作都要遵守的要求。" : "写清请求方式、路径、参数和返回值，以及参数为空时如何处理。"} />
      </label>
      <div className="ch-form-row">
        <label className="ch-field">
          <span className="ch-field-label">等待回复多少分钟后提醒</span>
          <input className="ch-input" name="timeout" type="number" min={1} max={525600} required
            defaultValue={suggestion?.reply_timeout_minutes ?? 30} />
        </label>
        <label className="ch-field">
          <span className="ch-field-label">同一问题无进展时，第几次返工请你决定</span>
          <input className="ch-input" name="rework" type="number" min={2} max={128} required
            defaultValue={suggestion?.rework_limit ?? 3} />
        </label>
      </div>
      <div className="ch-section-head">
        <span className="ch-field-hint">可写文件请填相对仓库根目录的路径，每行一个文件。同一文件只能交给一方。</span>
        {!suggestion && !template && <ActionButton type="button" size="sm" disabled={!!paths.frontend || !!paths.backend}
          disabledReason="先清空两边的文件列表，再填入示例"
          onClick={() => setPaths({
            frontend: "frontend/src/api.ts\nfrontend/src/App.tsx",
            backend: "backend/app/routes.py\nbackend/openapi.json",
          })}>填入便签示例路径</ActionButton>}
      </div>
      <div className="ch-form-row" style={{ gridTemplateColumns: "repeat(auto-fit, minmax(min(100%, 240px), 1fr))" }}>
        {developers.map(({ key, goal, deliverable, depends_on, budget_limit }) => (
          <div className="ch-card" key={key}>
            {showOptions && <strong>{key}{expanding && key === choices[first].key && " · 原开发者继续"}</strong>}
            <label className="ch-field">
              <span className="ch-field-label">{roleName(key)}目标</span>
              <textarea className="ch-textarea" name={`${key}-goal`} rows={2} maxLength={4096} required defaultValue={goal} />
            </label>
            <label className="ch-field">
              <span className="ch-field-label">{roleName(key)}交付物</span>
              <textarea className="ch-textarea" name={`${key}-deliverable`} rows={2} required defaultValue={deliverable} />
            </label>
            {showOptions && (
              <>
                <label className="ch-field">
                  <span className="ch-field-label">依赖的工作项（多个标识用逗号分隔）</span>
                  <input className="ch-input" name={`${key}-dependencies`} placeholder="无" defaultValue={depends_on?.join(", ")} />
                </label>
                <label className="ch-field">
                  <span className="ch-field-label">预算上限（{currency}）</span>
                  <input className="ch-input" name={`${key}-budget`} inputMode="decimal" placeholder="沿用任务预算"
                    defaultValue={budget_limit ?? ""} />
                </label>
              </>
            )}
            <label className="ch-field">
              <span className="ch-field-label">{roleName(key)}可写文件</span>
              <textarea className="ch-textarea ch-input-mono" name={`${key}-paths`} rows={3} required spellCheck={false}
                value={paths[key]} onChange={event => setPaths({ ...paths, [key]: event.target.value })} />
            </label>
          </div>
        ))}
      </div>
      {error && <ErrorNotice code={error} prefix="提交分工" />}
      <div className="ch-btn-group" style={{ justifyContent: "flex-end" }}>
        <ActionButton type="submit" variant="primary" disabled={!!disabledReason} disabledReason={disabledReason}>
          {expanding ? "确认分工并增加开发项" : suggestion && !edited ? "确认建议并保存分工"
            : template ? "确认并保存分工" : "确认接口并保存分工"}
        </ActionButton>
      </div>
    </form>
  );
}

function FileTransfer({ assignment, targets, disabledReason, onSave }: FormProps<Transfer> & {
  assignment: WorkAssignment; targets: string[];
}) {
  const [transfer, setTransfer] = useState<Transfer | null>(null);
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState("");
  const reason = disabledReason ?? (assignment.writable_paths.length === 1
    ? "每个开发工作项至少要保留一个可写文件" : undefined);

  return (
    <>
      <ActionButton size="sm" disabled={!!reason} disabledReason={reason} onClick={() => {
        setError("");
        setTransfer({ from_key: assignment.key, to_key: targets[0], path: assignment.writable_paths[0] });
      }}>转交文件</ActionButton>
      {transfer && (
        <ConfirmDialog open title="转交文件" confirmLabel="确认转交" danger={false} busy={busy}
          description={(
            <div className="ch-form-stack">
              <label className="ch-field">
                <span className="ch-field-label">从{roleName(transfer.from_key)}转出的文件</span>
                <select className="ch-select ch-input-mono" value={transfer.path} disabled={busy}
                  onChange={event => setTransfer({ ...transfer, path: event.target.value })}>
                  {assignment.writable_paths.map(path => <option key={path} value={path}>{path}</option>)}
                </select>
              </label>
              <label className="ch-field">
                <span className="ch-field-label">转交给</span>
                <select className="ch-select" value={transfer.to_key} disabled={busy}
                  onChange={event => setTransfer({ ...transfer, to_key: event.target.value })}>
                  {targets.map(key => <option key={key} value={key}>{roleName(key)}</option>)}
                </select>
              </label>
              {error && <ErrorNotice code={error} prefix="转交文件" />}
            </div>
          )}
          onCancel={() => setTransfer(null)}
          onConfirm={async () => {
            if (reason) return setError(reason);
            setBusy(true);
            setError("");
            const result = await onSave(transfer);
            setBusy(false);
            if (result.ok) setTransfer(null);
            else if (result.error) setError(result.error);
          }}
        />
      )}
    </>
  );
}

function ConsolidatePlan({ targets, disabledReason, onSave }: FormProps<Consolidation> & { targets: string[] }) {
  const [decision, setDecision] = useState<Consolidation | null>(null);
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState("");
  return (
    <>
      <ActionButton disabled={!!disabledReason} disabledReason={disabledReason} onClick={() => {
        setError("");
        setDecision({ target_key: "", reason: "" });
      }}>交给一人继续</ActionButton>
      {decision && (
        <ConfirmDialog open title="交给一人继续" confirmLabel="确认移交" danger={false} busy={busy}
          description={(
            <div className="ch-form-stack">
              <span>平台确认写入已停止后，所选开发者将接手所有文件，其他开发项停止。原分工、各工作区和代码差异都会保留。</span>
              <strong>接手人需要自行对照差异合并代码，逐项核对原需求，再提交新的候选版本。</strong>
              <label className="ch-field">
                <span className="ch-field-label">由谁继续开发？</span>
                <select className="ch-select" value={decision.target_key} disabled={busy}
                  onChange={event => setDecision({ ...decision, target_key: event.target.value })}>
                  <option value="" disabled>请选择接手人</option>
                  {targets.map(key => <option key={key} value={key}>{roleName(key)}</option>)}
                </select>
              </label>
              <label className="ch-field">
                <span className="ch-field-label">移交原因</span>
                <textarea className="ch-textarea" rows={3} maxLength={4096} disabled={busy} value={decision.reason}
                  onChange={event => setDecision({ ...decision, reason: event.target.value })} />
              </label>
              {error && <ErrorNotice code={error} prefix="移交工作" />}
            </div>
          )}
          onCancel={() => setDecision(null)}
          onConfirm={async () => {
            if (disabledReason) return setError(disabledReason);
            const reason = decision.reason.trim();
            if (!decision.target_key || !reason) return setError("请选择接手人并填写移交原因。");
            setBusy(true);
            setError("");
            const result = await onSave({ target_key: decision.target_key, reason });
            setBusy(false);
            if (result.ok) setDecision(null);
            else if (result.error) setError(result.error);
          }}
        />
      )}
    </>
  );
}

type CoordinatorProps = {
  run?: AgentSummary["sessions"][number]["runs"][number];
  result: { value?: AgentRunDetail; loading: boolean; error?: string } | null;
  disabledReason?: string;
  onStart: (workItemId: string) => Promise<CommandOutcome>;
};

function Coordinator({ item, run, result, disabledReason, onStart }: CoordinatorProps & { item: WorkItem }) {
  const [error, setError] = useState("");
  const handoff = result?.value?.handoff;
  const reason = disabledReason ?? (item.assignment && item.state !== "blocked"
    ? "仅在集成工作项等待开发交付时才能请求返工建议" : undefined);
  return (
    <div className="ch-card" style={{ overflowWrap: "anywhere" }}>
      <div className="ch-btn-group">
        <ActionButton disabled={!!reason} disabledReason={reason} onClick={async () => {
          setError("");
          const outcome = await onStart(item.work_item_id);
          if (outcome.error) setError(outcome.error);
        }}>
          {item.assignment ? "请协调 Agent 查看进度并提出返工建议" : "请协调 Agent 建议分工"}
        </ActionButton>
        <span className="ch-muted">使用项目默认模型，每次只运行一轮。</span>
      </div>
      {error && <ErrorNotice code={error} prefix="启动协调 Agent" />}
      {run?.state === "queued" && <span role="status">协调 Agent 正在排队…</span>}
      {run?.state === "running" && <span role="status">协调 Agent 正在整理建议…</span>}
      {(run?.state === "failed" || run?.state === "interrupted") && (
        <div className="ch-btn-group">
          <StatusBadge value={run.state} />
          {run.reason_code && <ErrorNotice code={run.reason_code} prefix="协调 Agent" />}
        </div>
      )}
      {result?.loading && <span role="status">正在读取协调建议…</span>}
      {result?.error && <ErrorNotice code={result.error} prefix="读取协调建议" />}
      {result?.value && !handoff && <span>{run?.handoff_summary ?? "本轮未返回协调建议，可展开运行详情查看原因。"}</span>}
      {handoff && !(item.assignment && handoff.plan) && (
        <div style={{ whiteSpace: "pre-wrap" }}>
          <strong>{handoff.reason === "agent_human_decision_required" ? "需要你决定" : "协调 Agent 的建议"}</strong>
          <div>{handoff.summary}</div>
          <div>{handoff.next_action}</div>
        </div>
      )}
    </div>
  );
}

export function WorkPlanPanel({
  task, agent, coordinator, onTransfer, onExpand, onConsolidate, disabledReason, onSave,
}: FormProps<Plan> & {
  task: Task; agent?: AgentSummary; coordinator: CoordinatorProps; onTransfer: FormProps<Transfer>["onSave"];
  onExpand: FormProps<Plan>["onSave"]; onConsolidate: FormProps<Consolidation>["onSave"];
}) {
  const currency = task.declaration.budget.currency;
  const latest = task.latest_requirement_change;
  const preset = latest && profiles[latest.profile];
  const template = latest && preset && "developers" in preset
    ? { developers: preset.developers, contract: latest.contract } : undefined;
  const agreement = template ? "共同约定" : "接口约定";
  const integration = task.work_items.find(item => item.assignment?.key === "integration");
  const plan = integration?.assignment;
  const runningReason = agent?.sessions.some(session => session.runs.some(run => run.state === "queued" || run.state === "running"))
    ? "请等当前轮次结束后再调整分工" : undefined;
  if (!plan) {
    if (task.state !== "active" || task.ordinary_progress_closed || task.cancellation
      || task.work_items.length !== 1 || !agent) return null;
    const [item] = task.work_items;
    const work = agent.work_items.find(entry => entry.work_item_id === item.work_item_id);
    if (!work || item.assignment) return null;
    const expanding = !!work.workspace_id;
    if (expanding) {
      if (!["ready", "running", "submitted"].includes(item.state)) return null;
    } else if (!["pending", "ready"].includes(item.state) || item.owner_session_id || work.owner_session_id
      || agent.sessions.some(session => session.policy?.role !== "coordinator")) return null;
    const result = coordinator.run?.work_item_revision === item.revision ? coordinator.result : null;
    const suggestion = result?.value?.handoff?.plan;
    const form = { currency, expanding, template, disabledReason: disabledReason ?? runningReason, onSave: expanding ? onExpand : onSave };
    return (
      <>
        {expanding && <span className="ch-muted">
          可请协调 Agent 根据写入记录和剩余预算建议分工，也可手动增加开发项。任务剩余 {agent.budget.remaining_budget} {currency}。
          如给原开发者设置预算上限，需包含此前已用的 {work.budget.effective_budget_cost} {currency}。
        </span>}
        <Coordinator item={item} {...coordinator} result={result} disabledReason={coordinator.disabledReason ?? runningReason} />
        {suggestion && (
          <details className="ch-disclosure" key={coordinator.run?.run_id} open>
            <summary><span>分工建议 · 确认前可调整</span><IconChevronDown size={14} /></summary>
            <WorkPlanForm {...form} suggestion={suggestion} />
          </details>
        )}
        <details className="ch-disclosure">
          <summary>
            <span>{expanding ? "手动增加开发项" : "手动分工"} · {template
              ? template.developers.map(item => roleName(item.key)).join("与") : "前端与后端"}</span>
            {!expanding && <span className="ch-muted">单人开发可直接启动新 Session</span>}
            <IconChevronDown size={14} />
          </summary>
          <WorkPlanForm key={template ? latest?.input_revision : undefined} {...form} />
        </details>
      </>
    );
  }

  const planRevision = Math.max(...task.work_items.map(item => item.assignment?.plan_revision ?? 0));
  const developerKeys = task.work_items.flatMap(({ assignment, state }) =>
    assignment && assignment.key !== "integration" && !assignment.transferred_to
      && !["accepted", "failed", "cancelled"].includes(state) ? [assignment.key] : []);
  return (
    <details className="ch-disclosure">
      <summary><span>查看或调整分工 v{planRevision} · {agreement} v{plan.contract_revision}</span><IconChevronDown size={14} /></summary>
      <div className="ch-disclosure-body ch-form-stack">
        {agent && integration && <Coordinator item={integration} {...coordinator} />}
        <div className="ch-btn-group">
          <IdChip label="起始提交" value={plan.base_commit} />
          <IdChip label="确认人" value={plan.confirmed_by} />
          <span className="ch-muted">等待回复 {plan.reply_timeout_minutes} 分钟后提醒，重复返工 {plan.rework_limit} 次请你决定。</span>
          <IdChip label="确认命令" value={plan.command_id} />
          {developerKeys.length > 1 && <ConsolidatePlan key={planRevision} targets={developerKeys}
            disabledReason={disabledReason ?? runningReason} onSave={onConsolidate} />}
        </div>
        <div style={{ whiteSpace: "pre-wrap", overflowWrap: "anywhere" }}>{plan.contract}</div>
        {task.work_items.map(item => {
          const assignment = item.assignment;
          if (!assignment) return null;
          return (
            <div className="ch-card" key={item.work_item_id}>
              <div className="ch-btn-group">
                <strong>{roleName(assignment.key)}</strong>
                <StatusBadge value={item.state} />
                {assignment.transferred_to && <strong>已移交给{roleName(assignment.transferred_to)}</strong>}
                {assignment.contract_revision !== plan.contract_revision && (
                  <span className="ch-muted">本项确认时使用{agreement} v{assignment.contract_revision}</span>
                )}
                <IdChip label="工作项" value={item.work_item_id} />
                {item.owner_session_id
                  ? <IdChip label={assignment.transferred_to ? "原会话" : "负责会话"} value={item.owner_session_id} />
                  : !assignment.transferred_to && <span className="ch-muted">{assignment.key === "integration" ? "由平台集成" : "尚未分配会话"}</span>}
                {!!item.waiting_for.length && <span className="ch-status warn">还在等{item.waiting_for.map(roleName).join("、")}</span>}
                {developerKeys.length > 1 && developerKeys.includes(assignment.key) && (
                  <FileTransfer key={assignment.plan_revision} assignment={assignment}
                    targets={developerKeys.filter(key => key !== assignment.key)}
                    disabledReason={disabledReason} onSave={onTransfer} />
                )}
              </div>
              <KeyValueGrid items={[
                { label: "目标", value: item.goal },
                { label: "交付物", value: assignment.deliverable },
                { label: "预算上限", value: assignment.budget_limit ? `${assignment.budget_limit} ${currency}` : "沿用任务预算" },
                { label: "候选版本", value: item.submitted_candidate_id
                  ? <IdChip label="候选" value={item.submitted_candidate_id} /> : assignment.transferred_to ? "移交后无需提交" : "尚未提交" },
                { label: "可写文件", value: assignment.writable_paths.length
                  ? assignment.writable_paths.map(path => <div key={path} className="ch-mono">{path}</div>) : "无" },
                { label: "依赖", value: assignment.depends_on.length ? assignment.depends_on.map(key => (
                  <div key={key}>{roleName(key)} {item.dependency_candidates[key]
                    ? <IdChip label="候选" value={item.dependency_candidates[key]} /> : "待提交"}</div>
                )) : "无" },
              ]} />
            </div>
          );
        })}
      </div>
    </details>
  );
}
