import { useState } from "react";
import { workItemName as itemName } from "../lib/format";
import type { ReviseWorkPlanRequest, Task } from "../types";
type RequirementChangeDraft = Pick<ReviseWorkPlanRequest, "goal" | "contract" | "changes" | "summary" | "affected_paths">;
import type { CommandOutcome } from "../useHub";
import { ConfirmDialog } from "./ConfirmDialog";
import { IconChevronDown } from "./Icons";
import { ActionButton, Callout, ErrorNotice, IdChip, KeyValueGrid, TimeText } from "./Primitives";

type Action = RequirementChangeDraft["changes"][number]["action"];
const actions: Record<Action, string> = { modify: "修改代码", recheck: "保留代码并复查", unchanged: "不受影响" };

function ChangeSummary({ change, previous }: { change: RequirementChangeDraft; previous: string }) {
  return (
    <div className="ch-form-stack" style={{ overflowWrap: "anywhere" }}>
      <KeyValueGrid items={[
        { label: "原要求", value: <span style={{ whiteSpace: "pre-wrap" }}>{previous}</span> },
        { label: "新要求", value: <span style={{ whiteSpace: "pre-wrap" }}>{change.goal}</span> },
      ]} />
      <div className="ch-card-subtle" style={{ gap: 8 }}>
        <div className="ch-field" style={{ gap: 4 }}>
          <span className="ch-field-label">接口与协作约定</span>
          <div style={{ whiteSpace: "pre-wrap", fontSize: 13 }}>{change.contract}</div>
        </div>
        {change.summary && (
          <div className="ch-field" style={{ gap: 4 }}>
            <span className="ch-field-label">变更说明</span>
            <div style={{ whiteSpace: "pre-wrap", fontSize: 13 }}>{change.summary}</div>
          </div>
        )}
        {change.affected_paths && change.affected_paths.length > 0 && (
          <div className="ch-field" style={{ gap: 6 }}>
            <span className="ch-field-label">受影响路径（{change.affected_paths.length}）</span>
            <div style={{ display: "flex", gap: 6, flexWrap: "wrap" }}>
              {change.affected_paths.map(path => (
                <span key={path} className="ch-code-inline">{path}</span>
              ))}
            </div>
          </div>
        )}
      </div>
      {change.changes.length > 0 && (
        <div className="ch-field" style={{ gap: 6 }}>
          <span className="ch-field-label">各开发项处理方式</span>
          <ul style={{ listStyle: "none", margin: 0, padding: 0, display: "flex", flexDirection: "column", gap: 8 }}>
            {change.changes.map(item => (
              <li key={item.key} className="ch-card-subtle" style={{ gap: 6 }}>
                <div style={{ display: "flex", alignItems: "center", gap: 8, flexWrap: "wrap" }}>
                  <strong>{itemName(item.key)}</strong>
                  <span className="ch-code-tag">{actions[item.action]}</span>
                </div>
                <div style={{ whiteSpace: "pre-wrap", fontSize: 13 }}>{item.goal}</div>
              </li>
            ))}
          </ul>
        </div>
      )}
    </div>
  );
}

type Developer = { key: string; goal: string; paths: string[]; planRevision: number };

function DeveloperFields({ item }: { item: Developer }) {
  const { key, goal } = item;
  const [action, setAction] = useState<Action>("modify");
  const [target, setTarget] = useState(goal);
  return (
    <div className="ch-card">
      <span className="ch-field-hint ch-input-mono" style={{ overflowWrap: "anywhere" }}>{item.paths.join("、")}</span>
      <label className="ch-field">
        <span className="ch-field-label">{itemName(key)}如何处理</span>
        <select className="ch-select" name={`${key}-action`} value={action}
          onChange={event => setAction(event.target.value as Action)}>
          {Object.entries(actions).map(([value, label]) => (
            <option key={value} value={value}>{label}</option>
          ))}
        </select>
      </label>
      <label className="ch-field">
        <span className="ch-field-label">{itemName(key)}目标</span>
        <textarea className="ch-textarea" name={`${key}-goal`} rows={3} maxLength={4096} required
          readOnly={action === "unchanged"} value={action === "unchanged" ? goal : target}
          onChange={event => setTarget(event.target.value)} />
      </label>
    </div>
  );
}

type RevisionProps = {
  task: Task; disabledReason?: string; onInspect: (id: string) => void;
  onSave: (change: RequirementChangeDraft) => Promise<CommandOutcome>;
};

function RevisionForm({ task, developers, disabledReason, onInspect, onSave }: RevisionProps & {
  developers: Developer[];
}) {
  const [pending, setPending] = useState<{ change: RequirementChangeDraft; version: number } | null>(null);
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState("");
  const [dialogError, setDialogError] = useState("");
  const currentContract = task.latest_requirement_change?.contract
    ?? task.work_items.find(item => item.assignment?.key === "integration")?.assignment?.contract
    ?? "";
  const writes = task.blockers.filter(blocker => blocker.code === "writes_unsettled");

  const preview = (event: React.FormEvent<HTMLFormElement>) => {
    event.preventDefault();
    if (disabledReason) return;
    const fields = new FormData(event.currentTarget);
    const read = (name: string) => String(fields.get(name) ?? "").trim();
    const goal = read("goal");
    const contract = read("contract");
    const summary = read("summary");
    const affectedPaths = read("affected_paths")
      .split("\n")
      .map(item => item.trim())
      .filter(Boolean);
    const changes = developers.map(item => {
      const action = read(`${item.key}-action`) as Action;
      return { key: item.key, action, goal: action === "unchanged" ? item.goal : read(`${item.key}-goal`) };
    });
    if (!developers.length) changes.push({ key: "solo", action: "modify", goal });
    if (!goal || !contract || changes.some(item => !item.goal)) {
      setError("请写明新要求、接口与协作约定以及每个开发项的目标。");
      return;
    }
    if (affectedPaths.length > 64) {
      setError("受影响路径最多填写 64 条。");
      return;
    }
    setError("");
    setDialogError("");
    const change: RequirementChangeDraft = {
      goal,
      contract,
      changes,
      ...(summary ? { summary } : {}),
      ...(affectedPaths.length > 0 ? { affected_paths: affectedPaths } : {}),
    };
    setPending({ change, version: task.version });
  };

  return (
    <details className="ch-disclosure">
      <summary><span>变更需求</span><IconChevronDown size={14} /></summary>
      <form className="ch-disclosure-body ch-form-stack" onSubmit={preview}>
        <div className="ch-goal-box" style={{ overflowWrap: "anywhere" }}>
          <div className="ch-field-label" style={{ marginBottom: 4 }}>当前要求</div>
          <div>{task.declaration.goal}</div>
        </div>
        <div className="ch-form-stack">
          <label className="ch-field">
            <span className="ch-field-label">新要求</span>
            <textarea className="ch-textarea" name="goal" rows={3} maxLength={4096} required
              defaultValue={task.declaration.goal} placeholder="描述变更后的交付目标和验收标准" />
          </label>
          <label className="ch-field">
            <span className="ch-field-label">新接口与协作约定</span>
            <textarea className="ch-textarea" name="contract" rows={3} maxLength={4096} required
              defaultValue={currentContract} placeholder="写明各方需共同遵守的接口协议、数据结构或约束条件" />
          </label>
          <label className="ch-field">
            <span className="ch-field-label">变更说明（选填）</span>
            <textarea className="ch-textarea" name="summary" rows={2} maxLength={2048}
              defaultValue={task.latest_requirement_change?.summary ?? ""}
              placeholder="简述本次需求调整的背景和重点变化" />
          </label>
          <label className="ch-field">
            <span className="ch-field-label">受影响路径（选填，每行一条相对路径或 Glob 规则）</span>
            <textarea className="ch-textarea ch-input-mono" name="affected_paths" rows={2} spellCheck={false}
              defaultValue={(task.latest_requirement_change?.affected_paths ?? []).join("\n")}
              placeholder={"例如：\nsrc/api/**\nweb/src/pages/Home.tsx"} />
            <span className="ch-field-hint">最多 64 条，帮助开发 Agent 和协作者快速定位需修改或复查的文件范围。</span>
          </label>
          <span className="ch-field-hint">{developers.length
            ? "请逐项核对。只有目标和依赖都没变的工作才选「不受影响」，该项会按原目标继续。"
            : "由当前开发工作项按新要求修改，保留原会话和工作区。已有候选需要重新提交。"}</span>
          {developers.length > 0 && (
            <div className="ch-form-row" style={{ gridTemplateColumns: "repeat(auto-fit, minmax(min(100%, 240px), 1fr))" }}>
              {developers.map(item => <DeveloperFields key={`${item.key}:${item.planRevision}`} item={item} />)}
            </div>
          )}
        </div>
        {writes.length > 0 && (
          <Callout tone="warn" title="有写入尚未核对">
            请先核对原操作，确认写入已结束。
            {writes.map(({ object_id }) => object_id && <IdChip key={object_id} label="操作" value={object_id}
              jumpTitle="查询原操作" onClick={() => onInspect(object_id)} />)}
          </Callout>
        )}
        {error && <ErrorNotice code={error} prefix="变更需求" />}
        <div className="ch-btn-group" style={{ justifyContent: "flex-end" }}>
          <ActionButton type="submit" variant="primary" disabled={!!disabledReason} disabledReason={disabledReason}>
            核对需求变更
          </ActionButton>
        </div>
      </form>
      {pending && (
        <ConfirmDialog
          open
          size="lg"
          title="确认让新需求生效？"
          confirmLabel="确认变更"
          danger={false}
          busy={busy}
          description={(
            <div className="ch-form-stack">
              <ChangeSummary previous={task.declaration.goal} change={pending.change} />
              <Callout>现有代码会保留，变更后需重新验收。</Callout>
              {dialogError && <ErrorNotice code={dialogError} prefix="变更需求失败" />}
            </div>
          )}
          onCancel={() => {
            if (!busy) {
              setDialogError("");
              setPending(null);
            }
          }}
          onConfirm={() => {
            if (busy) return;
            if (disabledReason || pending.version !== task.version) {
              const msg = disabledReason ?? "任务已更新，请按最新分工重新核对变更。";
              setDialogError(msg);
              setError(msg);
              return;
            }
            setDialogError("");
            setError("");
            setBusy(true);
            void onSave(pending.change).then(result => {
              if (result.ok) {
                setPending(null);
              } else {
                const msg = result.error || "需求变更提交失败，请重试";
                setDialogError(msg);
                setError(msg);
              }
            }).finally(() => {
              setBusy(false);
            });
          }}
        />
      )}
    </details>
  );
}

export function RequirementRevision(props: RevisionProps) {
  const { task } = props;
  const latest = task.latest_requirement_change;
  const developers = task.work_items.flatMap(({ assignment, state, goal }) =>
    assignment && assignment.key !== "integration" && !assignment.transferred_to && state !== "cancelled"
      ? [{ key: assignment.key, goal, paths: assignment.writable_globs, planRevision: assignment.plan_revision }] : []);
  const canRevise = (task.state === "active" || task.state === "paused")
    && !task.ordinary_progress_closed && !task.cancellation;
  return (
    <>
      {latest && (
        <details className="ch-disclosure" open>
          <summary><span>最近确认的需求变更 · 输入 v{latest.input_revision}</span><IconChevronDown size={14} /></summary>
          <div className="ch-disclosure-body ch-form-stack">
            <div className="ch-btn-group">
              <IdChip label="确认人" value={latest.confirmed_by} />
              <span>生效时间</span><TimeText value={latest.confirmed_at} />
            </div>
            <ChangeSummary change={latest} previous={latest.previous_goal} />
          </div>
        </details>
      )}
      {canRevise && (
        <RevisionForm key={latest?.input_revision} {...props} developers={developers} />
      )}
    </>
  );
}
