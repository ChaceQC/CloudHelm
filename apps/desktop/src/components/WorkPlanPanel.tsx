import { useState } from "react";
import type { AgentSummary } from "../agent-contract.generated";
import type { Task, WorkAssignment } from "../types";
import type { CommandOutcome } from "../useHub";
import { ConfirmDialog } from "./ConfirmDialog";
import { IconChevronDown } from "./Icons";
import { ActionButton, ErrorNotice, IdChip, KeyValueGrid, StatusBadge } from "./Primitives";

const developers = ["frontend", "backend"] as const;
const labels: Record<string, string> = { frontend: "前端", backend: "后端", integration: "集成" };
const roleName = (key: string) => labels[key] ?? key;

type Plan = {
  contract: string;
  developers: { key: typeof developers[number]; goal: string; deliverable: string; writable_paths: string[] }[];
};

type Transfer = { from_key: string; to_key: string; path: string };
type FormProps<T> = { disabledReason?: string; onSave: (value: T) => Promise<CommandOutcome> };

function WorkPlanForm({ disabledReason, onSave }: FormProps<Plan>) {
  const [paths, setPaths] = useState({ frontend: "", backend: "" });
  const [error, setError] = useState("");

  const submit = async (event: React.FormEvent<HTMLFormElement>) => {
    event.preventDefault();
    if (disabledReason) return;
    const fields = new FormData(event.currentTarget);
    const read = (name: string) => String(fields.get(name)).trim();
    const contract = read("contract");
    const items = developers.map(key => ({
      key, goal: read(`${key}-goal`), deliverable: read(`${key}-deliverable`),
      writable_paths: paths[key].split("\n").map(path => path.trim()).filter(Boolean),
    }));
    if (!contract || items.some(item => !item.goal || !item.deliverable || !item.writable_paths.length)) {
      setError("请填写接口约定，并为前后端分别填写目标、交付物和可写文件。");
      return;
    }
    setError("");
    const result = await onSave({ contract, developers: items });
    if (result.error) setError(result.error);
  };

  return (
    <form className="ch-disclosure-body ch-form-stack" onSubmit={submit}>
      <span className="ch-muted">确认后，前后端共用这份接口约定。原工作项改为集成，等待双方交付代码。</span>
      <label className="ch-field">
        <span className="ch-field-label">接口约定</span>
        <textarea className="ch-textarea" name="contract" rows={3} required
          placeholder="写清请求方式、路径、参数和返回值，以及参数为空时如何处理。" />
      </label>
      <div className="ch-section-head">
        <span className="ch-field-hint">可写文件请填相对仓库根目录的路径，每行一个文件。同一文件只能交给一方。</span>
        <ActionButton type="button" size="sm" disabled={!!paths.frontend || !!paths.backend}
          disabledReason="先清空两边的文件列表，再填入示例"
          onClick={() => setPaths({
            frontend: "frontend/src/api.ts\nfrontend/src/App.tsx",
            backend: "backend/app/routes.py\nbackend/openapi.json",
          })}>填入便签示例路径</ActionButton>
      </div>
      <div className="ch-form-row" style={{ gridTemplateColumns: "repeat(auto-fit, minmax(min(100%, 240px), 1fr))" }}>
        {developers.map(key => (
          <div className="ch-card" key={key}>
            <label className="ch-field">
              <span className="ch-field-label">{roleName(key)}目标</span>
              <textarea className="ch-textarea" name={`${key}-goal`} rows={2} maxLength={4096} required />
            </label>
            <label className="ch-field">
              <span className="ch-field-label">{roleName(key)}交付物</span>
              <input className="ch-input" name={`${key}-deliverable`} required />
            </label>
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
          确认接口并保存分工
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

export function WorkPlanPanel({ task, agent, onTransfer, ...form }: FormProps<Plan> & {
  task: Task; agent?: AgentSummary; onTransfer: FormProps<Transfer>["onSave"];
}) {
  const plan = task.work_items.reduce<WorkAssignment | null>((latest, item) =>
    item.assignment && (!latest || item.assignment.plan_revision > latest.plan_revision)
      ? item.assignment : latest, null);
  if (!plan) {
    const [item] = task.work_items;
    if (task.state !== "active" || task.ordinary_progress_closed || task.cancellation
      || task.work_items.length !== 1 || !["pending", "ready"].includes(item.state) || item.owner_session_id
      || !agent || agent.sessions.length || !agent.work_items.some(work => work.work_item_id === item.work_item_id
        && !work.workspace_id && !work.owner_session_id)) return null;
    return (
      <details className="ch-disclosure">
        <summary><span>手动分工 · 前端与后端</span><span className="ch-muted">单人开发可直接启动新 Session</span><IconChevronDown size={14} /></summary>
        <WorkPlanForm {...form} />
      </details>
    );
  }

  const developerKeys = task.work_items.flatMap(({ assignment }) =>
    assignment && assignment.key !== "integration" ? [assignment.key] : []);
  return (
    <details className="ch-disclosure" open>
      <summary><span>任务分工 v{plan.plan_revision} · 接口约定 v{plan.contract_revision}</span><IconChevronDown size={14} /></summary>
      <div className="ch-disclosure-body ch-form-stack">
        <div className="ch-btn-group">
          <IdChip label="起始提交" value={plan.base_commit} />
          <IdChip label="确认人" value={plan.confirmed_by} />
          <IdChip label="确认命令" value={plan.command_id} />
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
                <IdChip label="工作项" value={item.work_item_id} />
                {item.owner_session_id
                  ? <IdChip label="负责会话" value={item.owner_session_id} />
                  : <span className="ch-muted">{assignment.key === "integration" ? "由平台集成" : "尚未分配会话"}</span>}
                {!!item.waiting_for.length && <span className="ch-status warn">还在等{item.waiting_for.map(roleName).join("、")}</span>}
                {assignment.key !== "integration" && (
                  <FileTransfer key={assignment.plan_revision} assignment={assignment}
                    targets={developerKeys.filter(key => key !== assignment.key)}
                    disabledReason={form.disabledReason} onSave={onTransfer} />
                )}
              </div>
              <KeyValueGrid items={[
                { label: "目标", value: item.goal },
                { label: "交付物", value: assignment.deliverable },
                { label: "候选版本", value: item.submitted_candidate_id
                  ? <IdChip label="候选" value={item.submitted_candidate_id} /> : "尚未提交" },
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
