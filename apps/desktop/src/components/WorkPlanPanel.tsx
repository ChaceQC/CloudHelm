import { useState } from "react";
import type { AgentRunDetail, AgentSummary } from "../agent-contract.generated";
import { workItemName as roleName } from "../lib/format";
import type { Task, WorkAssignment, WorkItem } from "../types";
import type { CommandOutcome } from "../useHub";
import { ConfirmDialog } from "./ConfirmDialog";
import { IconChevronDown } from "./Icons";
import { ActionButton, ErrorNotice, IdChip, KeyValueGrid, StatusBadge } from "./Primitives";

type SuggestionPlan = NonNullable<NonNullable<AgentRunDetail["handoff"]>["plan"]>;
type WorkPlanPayload = {
  contract: string;
  developers: {
    key: string;
    goal: string;
    deliverable: string;
    writable_globs: string[];
    depends_on?: string[];
    budget_limit?: string | null;
  }[];
  reply_timeout_minutes: number;
  rework_limit: number;
};
type DeveloperDraft = {
  id: number;
  key: string;
  goal: string;
  deliverable: string;
  globsText: string;
  dependsOnText: string;
  budgetLimit: string;
};
type Transfer = { from_key: string; to_key: string; path: string };
type Consolidation = { target_key: string; reason: string };
type FormProps<T> = { disabledReason?: string; onSave: (value: T) => Promise<CommandOutcome> };

const ASSIGNMENT_KEY_RE = /^[a-z][a-z0-9_-]{0,31}$/;
const MIN_DEVELOPERS = 2;
const MAX_DEVELOPERS = 8;

function initialDrafts(suggestion?: SuggestionPlan): DeveloperDraft[] {
  if (suggestion?.developers.length) {
    return suggestion.developers.map((item, index) => ({
      id: index + 1,
      key: item.key,
      goal: item.goal,
      deliverable: item.deliverable,
      globsText: item.writable_globs.join("\n"),
      dependsOnText: item.depends_on?.join(", ") ?? "",
      budgetLimit: item.budget_limit ?? "",
    }));
  }
  return [
    { id: 1, key: "work_1", goal: "", deliverable: "", globsText: "", dependsOnText: "", budgetLimit: "" },
    { id: 2, key: "work_2", goal: "", deliverable: "", globsText: "", dependsOnText: "", budgetLimit: "" },
  ];
}

function nextWorkKey(drafts: DeveloperDraft[]): string {
  const existing = new Set(drafts.map(item => item.key.trim()));
  for (let index = 1; index <= MAX_DEVELOPERS + 8; index += 1) {
    const candidate = `work_${index}`;
    if (!existing.has(candidate)) return candidate;
  }
  return `work_${Date.now() % 1000}`;
}

function WorkPlanForm({ suggestion, currency, expanding, disabledReason, onSave }: FormProps<WorkPlanPayload> & {
  suggestion?: SuggestionPlan; currency: string; expanding: boolean;
}) {
  const [drafts, setDrafts] = useState<DeveloperDraft[]>(() => initialDrafts(suggestion));
  const [nextId, setNextId] = useState(() => (suggestion?.developers.length ?? 2) + 1);
  const [firstId, setFirstId] = useState(() => initialDrafts(suggestion)[0]?.id ?? 1);
  const [contract, setContract] = useState(() => suggestion?.contract ?? "");
  const [timeout, setTimeoutValue] = useState(() => String(suggestion?.reply_timeout_minutes ?? 30));
  const [rework, setRework] = useState(() => String(suggestion?.rework_limit ?? 3));
  const [edited, setEdited] = useState(false);
  const [error, setError] = useState("");

  const orderedDrafts = expanding
    ? [
      ...drafts.filter(item => item.id === firstId),
      ...drafts.filter(item => item.id !== firstId),
    ]
    : drafts;

  const updateDraft = (id: number, patch: Partial<DeveloperDraft>) => {
    setEdited(true);
    setDrafts(current => current.map(item => (item.id === id ? { ...item, ...patch } : item)));
  };

  const addDraft = () => {
    if (drafts.length >= MAX_DEVELOPERS) return;
    const id = nextId;
    setNextId(id + 1);
    setEdited(true);
    setDrafts(current => [
      ...current,
      { id, key: nextWorkKey(current), goal: "", deliverable: "", globsText: "", dependsOnText: "", budgetLimit: "" },
    ]);
  };

  const removeDraft = (id: number) => {
    if (drafts.length <= MIN_DEVELOPERS) return;
    setEdited(true);
    setDrafts(current => {
      const remaining = current.filter(item => item.id !== id);
      if (id === firstId && remaining[0]) setFirstId(remaining[0].id);
      return remaining;
    });
  };

  const submit = async (event: React.FormEvent<HTMLFormElement>) => {
    event.preventDefault();
    if (disabledReason) return;
    const trimmedContract = contract.trim();
    const seenKeys = new Set<string>();
    const items: WorkPlanPayload["developers"] = [];
    for (const draft of orderedDrafts) {
      const key = draft.key.trim();
      const goal = draft.goal.trim();
      const deliverable = draft.deliverable.trim();
      const writableGlobs = draft.globsText.split("\n").map(line => line.trim()).filter(Boolean);
      if (!ASSIGNMENT_KEY_RE.test(key) || key === "integration") {
        setError("工作项标识需为小写字母开头，可含数字、连字符或下划线（不能使用 integration）。");
        return;
      }
      if (seenKeys.has(key)) {
        setError(`工作项标识 "${key}" 重复，请为每个工作项设置不同标识。`);
        return;
      }
      seenKeys.add(key);
      if (!goal || !deliverable || !writableGlobs.length || writableGlobs.length > 128) {
        setError("请为每个工作项填写目标、交付物和 1 至 128 条可写范围规则。");
        return;
      }
      const dependsOn = draft.dependsOnText.split(/[,，\s]+/).filter(Boolean);
      items.push({
        key,
        goal,
        deliverable,
        writable_globs: writableGlobs,
        depends_on: dependsOn,
        budget_limit: draft.budgetLimit.trim() || null,
      });
    }
    if (!trimmedContract || items.length < MIN_DEVELOPERS || items.length > MAX_DEVELOPERS) {
      setError("请填写接口约定，并保持 2 至 8 个开发工作项。");
      return;
    }
    setError("");
    const result = await onSave({
      contract: trimmedContract,
      developers: items,
      reply_timeout_minutes: Number(timeout),
      rework_limit: Number(rework),
    });
    if (result.error) setError(result.error);
  };

  return (
    <form className="ch-disclosure-body ch-form-stack" onSubmit={submit}>
      {expanding ? (
        <label className="ch-field">
          <span className="ch-field-label">原开发者继续负责哪一项？</span>
          <select className="ch-select" value={firstId} onChange={event => {
            setEdited(true);
            setFirstId(Number(event.target.value));
          }}>
            {drafts.map(item => (
              <option key={item.id} value={item.id}>{roleName(item.key.trim() || `work_${item.id}`)}</option>
            ))}
          </select>
          <span className="ch-field-hint">
            所选工作项沿用原会话和工作区，原开发者改过的文件需落在这一项的可写范围内。
          </span>
        </label>
      ) : <span className="ch-muted">确认后将按此分工拆分 2 至 8 个开发项，原工作项转为集成。</span>}

      <label className="ch-field">
        <span className="ch-field-label">接口约定</span>
        <textarea className="ch-textarea" rows={3} required value={contract}
          onChange={event => { setEdited(true); setContract(event.target.value); }}
          placeholder="写清模块职责边界、接口路径、数据结构、参数返回值及边界情况处理方式。" />
      </label>

      <div className="ch-form-row">
        <label className="ch-field">
          <span className="ch-field-label">等待回复多少分钟后提醒</span>
          <input className="ch-input" type="number" min={1} max={525600} required
            value={timeout} onChange={event => { setEdited(true); setTimeoutValue(event.target.value); }} />
        </label>
        <label className="ch-field">
          <span className="ch-field-label">同一问题无进展时，第几次返工请你决定</span>
          <input className="ch-input" type="number" min={2} max={128} required
            value={rework} onChange={event => { setEdited(true); setRework(event.target.value); }} />
        </label>
      </div>

      <div className="ch-btn-group" style={{ justifyContent: "space-between", alignItems: "center" }}>
        <span className="ch-field-hint">
          可写范围支持每行一条相对路径或 Glob 规则（如 src/api/**、web/**/*.tsx），不同工作项的范围不能重叠。
        </span>
        <ActionButton size="sm" type="button" onClick={addDraft}
          disabled={drafts.length >= MAX_DEVELOPERS}
          disabledReason={drafts.length >= MAX_DEVELOPERS ? "最多配置 8 个开发工作项" : undefined}>
          + 添加工作项（{drafts.length}/{MAX_DEVELOPERS}）
        </ActionButton>
      </div>

      <div className="ch-form-row" style={{ gridTemplateColumns: "repeat(auto-fit, minmax(min(100%, 260px), 1fr))" }}>
        {orderedDrafts.map(draft => (
          <div className="ch-card" key={draft.id}>
            <div className="ch-btn-group" style={{ justifyContent: "space-between", alignItems: "center" }}>
              <strong>
                {draft.key.trim() || "未命名工作项"}
                {expanding && draft.id === firstId && " · 原开发者继续"}
              </strong>
              <ActionButton size="sm" type="button" onClick={() => removeDraft(draft.id)}
                disabled={drafts.length <= MIN_DEVELOPERS}
                disabledReason={drafts.length <= MIN_DEVELOPERS ? "至少保留 2 个开发工作项" : undefined}>
                移除
              </ActionButton>
            </div>
            <label className="ch-field">
              <span className="ch-field-label">工作项标识</span>
              <input className="ch-input ch-input-mono" required maxLength={32}
                placeholder="例如 api、web、worker"
                value={draft.key} onChange={event => updateDraft(draft.id, { key: event.target.value })} />
            </label>
            <label className="ch-field">
              <span className="ch-field-label">目标</span>
              <textarea className="ch-textarea" rows={2} maxLength={4096} required
                value={draft.goal} onChange={event => updateDraft(draft.id, { goal: event.target.value })} />
            </label>
            <label className="ch-field">
              <span className="ch-field-label">交付物</span>
              <textarea className="ch-textarea" rows={2} required
                value={draft.deliverable} onChange={event => updateDraft(draft.id, { deliverable: event.target.value })} />
            </label>
            <label className="ch-field">
              <span className="ch-field-label">可写范围（每行一条路径或 Glob）</span>
              <textarea className="ch-textarea ch-input-mono" rows={3} required spellCheck={false}
                placeholder={"src/api/**\nshared/types.ts"}
                value={draft.globsText} onChange={event => updateDraft(draft.id, { globsText: event.target.value })} />
            </label>
            <label className="ch-field">
              <span className="ch-field-label">依赖的工作项（多个标识用逗号分隔）</span>
              <input className="ch-input" placeholder="无"
                value={draft.dependsOnText} onChange={event => updateDraft(draft.id, { dependsOnText: event.target.value })} />
            </label>
            <label className="ch-field">
              <span className="ch-field-label">预算上限（{currency}）</span>
              <input className="ch-input" inputMode="decimal" placeholder="沿用任务预算"
                value={draft.budgetLimit} onChange={event => updateDraft(draft.id, { budgetLimit: event.target.value })} />
            </label>
          </div>
        ))}
      </div>

      {error && <ErrorNotice code={error} prefix="提交分工" />}
      <div className="ch-btn-group" style={{ justifyContent: "flex-end" }}>
        <ActionButton type="submit" variant="primary" disabled={!!disabledReason} disabledReason={disabledReason}>
          {expanding ? "确认分工并增加开发项" : suggestion && !edited ? "确认建议并保存分工" : "确认接口并保存分工"}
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
  const globs = assignment.writable_globs;
  const reason = disabledReason ?? (globs.length <= 1
    ? "每个开发工作项至少要保留一条可写规则" : undefined);

  return (
    <>
      <ActionButton size="sm" disabled={!!reason} disabledReason={reason} onClick={() => {
        setError("");
        setTransfer({ from_key: assignment.key, to_key: targets[0], path: globs[0] });
      }}>转交范围</ActionButton>
      {transfer && (
        <ConfirmDialog open title="转交可写范围" confirmLabel="确认转交" danger={false} busy={busy}
          description={(
            <div className="ch-form-stack">
              <label className="ch-field">
                <span className="ch-field-label">从{roleName(transfer.from_key)}转出的规则</span>
                <select className="ch-select ch-input-mono" value={transfer.path} disabled={busy}
                  onChange={event => setTransfer({ ...transfer, path: event.target.value })}>
                  {globs.map(pattern => <option key={pattern} value={pattern}>{pattern}</option>)}
                </select>
              </label>
              <label className="ch-field">
                <span className="ch-field-label">转交给</span>
                <select className="ch-select" value={transfer.to_key} disabled={busy}
                  onChange={event => setTransfer({ ...transfer, to_key: event.target.value })}>
                  {targets.map(key => <option key={key} value={key}>{roleName(key)}</option>)}
                </select>
              </label>
              {error && <ErrorNotice code={error} prefix="转交范围" />}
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
              <span>确认后所选开发者将接手全部可写范围，其他开发项停止，现有工作区和改动会保留。</span>
              <strong>接手人需合并已有改动后重新提交候选。</strong>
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
}: FormProps<WorkPlanPayload> & {
  task: Task; agent?: AgentSummary; coordinator: CoordinatorProps; onTransfer: FormProps<Transfer>["onSave"];
  onExpand: FormProps<WorkPlanPayload>["onSave"]; onConsolidate: FormProps<Consolidation>["onSave"];
}) {
  const currency = task.declaration.budget.currency;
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
    const form = { currency, expanding, disabledReason: disabledReason ?? runningReason, onSave: expanding ? onExpand : onSave };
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
            <span>{expanding ? "手动增加开发项" : "手动分工"}</span>
            {!expanding && <span className="ch-muted">单人开发可直接启动新 Session</span>}
            <IconChevronDown size={14} />
          </summary>
          <WorkPlanForm {...form} />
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
      <summary><span>查看或调整分工 v{planRevision} · 接口约定 v{plan.contract_revision}</span><IconChevronDown size={14} /></summary>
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
          const globs = assignment.writable_globs;
          return (
            <div className="ch-card" key={item.work_item_id}>
              <div className="ch-btn-group">
                <strong>{roleName(assignment.key)}</strong>
                <StatusBadge value={item.state} />
                {assignment.transferred_to && <strong>已移交给{roleName(assignment.transferred_to)}</strong>}
                {assignment.contract_revision !== plan.contract_revision && (
                  <span className="ch-muted">本项确认时使用接口约定 v{assignment.contract_revision}</span>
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
                { label: "可写范围", value: globs.length
                  ? globs.map(pattern => <div key={pattern} className="ch-mono">{pattern}</div>) : "无" },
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
