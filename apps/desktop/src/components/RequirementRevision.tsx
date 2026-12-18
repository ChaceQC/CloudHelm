import { useState } from "react";
import { workItemName as itemName } from "../lib/format";
import { availableProfiles, profiles } from "../lib/noteRequirements";
import type { RequirementChange, Task } from "../types";
import type { CommandOutcome } from "../useHub";
import { ConfirmDialog } from "./ConfirmDialog";
import { IconChevronDown } from "./Icons";
import { ActionButton, Callout, ErrorNotice, IdChip, KeyValueGrid, TimeText } from "./Primitives";

type Profile = RequirementChange["profile"];
type Action = RequirementChange["changes"][number]["action"];
const actions = { modify: "修改代码", recheck: "保留代码并复查", unchanged: "不受影响" };

function ChangeSummary({ change, previous }: { change: RequirementChange; previous: string }) {
  const profile = profiles[change.profile];
  return (
    <div className="ch-form-stack" style={{ whiteSpace: "pre-wrap", overflowWrap: "anywhere" }}>
      <KeyValueGrid items={[
        { label: "原要求", value: previous },
        { label: "新要求", value: change.goal },
      ]} />
      <div><strong>{"developers" in profile ? "共同约定" : "接口约定"}</strong>　{change.contract}</div>
      <div><strong>{profile.label}</strong>　{profile.check}</div>
      {change.changes.map(item => (
        <div key={item.key}><strong>{itemName(item.key)} · {actions[item.action]}</strong>　{item.goal}</div>
      ))}
    </div>
  );
}

type Developer = { key: string; goal: string; paths: string[]; independent: boolean; planRevision: number };

function suggestedChange(item: Developer, profile: Profile, previousProfile?: Profile) {
  const { goal, paths } = item;
  const preset = profiles[profile];
  if ("developers" in preset) {
    const work = preset.developers.filter(developer => paths.includes(developer.writable_paths[0]));
    const tabOnly = profile === "copy-revised" && paths.length === 1 && work[0]?.key === "tab";
    const action: Action = tabOnly && item.independent ? "unchanged" : tabOnly || !work.length ? "recheck" : "modify";
    return { action, target: work.map(developer => developer.goal).join("") || goal, mustModify: action === "modify" };
  }
  const param = profile === "keyword" ? "keyword" : "q";
  const keepRequest = profile === "body" && previousProfile !== "keyword";
  const server = paths.includes("backend/app/routes.py");
  const spec = paths.includes("backend/openapi.json");
  const api = paths.includes("frontend/src/api.ts");
  const page = paths.includes("frontend/src/App.tsx");
  const action: Action = server || spec || page || (api && !keepRequest) ? "modify" : "recheck";
  const target = [
    server && `按 ${param} 查询便签，${preset.match}。`,
    spec && `在 OpenAPI 中写明 ${param} 参数和匹配范围。`,
    api && (keepRequest ? "核对请求仍用 q，保留请求代码。" : `使用 ${param} 请求便签列表。`),
    page && (profile === "body"
      ? "把「按标题搜索」改为「搜索标题或正文」，复查无匹配时的提示。"
      : `页面用 ${param} 搜索便签，展示服务端结果。改名或新增后按当前搜索词重查。`),
  ].filter(Boolean).join("") || goal;
  return { action, target, mustModify: false };
}

function DeveloperFields({ item, profile, previousProfile }: {
  item: Developer; profile: Profile; previousProfile?: Profile;
}) {
  const { key, goal } = item;
  const suggested = suggestedChange(item, profile, previousProfile);
  const [action, setAction] = useState<Action>(suggested.action);
  const [target, setTarget] = useState(suggested.target);
  return (
    <div className="ch-card">
      <span className="ch-field-hint ch-input-mono" style={{ overflowWrap: "anywhere" }}>{item.paths.join("、")}</span>
      <label className="ch-field">
        <span className="ch-field-label">{itemName(key)}如何处理</span>
        <select className="ch-select" name={`${key}-action`} value={action}
          onChange={event => setAction(event.target.value as Action)}>
          {Object.entries(actions).map(([value, label]) => (
            <option key={value} value={value} disabled={suggested.mustModify && value !== "modify"}>{label}</option>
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
  onSave: (change: RequirementChange) => Promise<CommandOutcome>;
};

function RevisionForm({ task, developers, choices, disabledReason, onInspect, onSave }: RevisionProps & {
  developers: Developer[]; choices: Profile[];
}) {
  const previousProfile = task.latest_requirement_change?.profile;
  const [profile, setProfile] = useState<Profile>(previousProfile === "title" ? "body"
    : previousProfile && choices.includes(previousProfile) ? previousProfile : choices[0]);
  const [pending, setPending] = useState<{ change: RequirementChange; version: number } | null>(null);
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState("");
  const preset = profiles[profile];
  const agreement = "developers" in preset ? "共同约定" : "接口约定";
  const writes = task.blockers.filter(blocker => blocker.code === "writes_unsettled");

  const preview = (event: React.FormEvent<HTMLFormElement>) => {
    event.preventDefault();
    if (disabledReason) return;
    const fields = new FormData(event.currentTarget);
    const read = (name: string) => String(fields.get(name)).trim();
    const goal = read("goal");
    const contract = read("contract");
    const changes = developers.map(item => {
      const action = read(`${item.key}-action`) as Action;
      return { key: item.key, action, goal: action === "unchanged" ? item.goal : read(`${item.key}-goal`) };
    });
    if (!developers.length) changes.push({ key: "solo", action: "modify", goal });
    if (!goal || !contract || changes.some(item => !item.goal)) {
      setError(`请写明新要求、${agreement}和每个开发项的目标。`);
      return;
    }
    setError("");
    setPending({ change: { profile, goal, contract, changes }, version: task.version });
  };

  return (
    <details className="ch-disclosure">
      <summary><span>变更需求 · 便签项目</span><IconChevronDown size={14} /></summary>
      <form className="ch-disclosure-body ch-form-stack" onSubmit={preview}>
        <div className="ch-goal-box" style={{ overflowWrap: "anywhere" }}>当前要求　{task.declaration.goal}</div>
        <label className="ch-field">
          <span className="ch-field-label">检查方式</span>
          <select className="ch-select" value={profile} onChange={event => setProfile(event.target.value as Profile)}>
            {choices.map(value => <option key={value} value={value}>{profiles[value].label}</option>)}
          </select>
          <span className="ch-field-hint">{choices.length > 1 ? "切换检查方式会重新填写下方建议。"
            : "等所有人提交初版候选、写入结束后，再确认追加要求。请在进入合并队列前完成这一步。"}{preset.check}</span>
        </label>
        <div className="ch-form-stack" key={profile}>
          <label className="ch-field">
            <span className="ch-field-label">新要求</span>
            <textarea className="ch-textarea" name="goal" rows={2} maxLength={4096} required
              defaultValue={preset.goal} />
          </label>
          <label className="ch-field">
            <span className="ch-field-label">新{agreement}</span>
            <textarea className="ch-textarea" name="contract" rows={3} maxLength={4096} required
              defaultValue={preset.contract} />
          </label>
          <span className="ch-field-hint">{developers.length
            ? "请逐项核对。只有目标和依赖都没变的工作才选「不受影响」，该项会按原目标继续。"
            : profile === "copy-initial" || profile === "migration-initial"
              ? "确认初始要求后，可直接开始单人开发，也可展开「手动分工」按文件分给两人。"
              : "由一人按新要求修改，保留原会话和工作区。已有候选需要重新提交。"}</span>
          <div className="ch-form-row" style={{ gridTemplateColumns: "repeat(auto-fit, minmax(min(100%, 240px), 1fr))" }}>
            {developers.map(item => <DeveloperFields key={`${item.key}:${item.planRevision}`} item={item}
              profile={profile} previousProfile={previousProfile} />)}
          </div>
        </div>
        {writes.length > 0 && (
          <Callout tone="warn" title="有写入尚未核对">
            请先按原操作编号核对写入，确认已结束或安全停止。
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
        <ConfirmDialog open title="确认让新需求生效？" confirmLabel="确认变更" danger={false} busy={busy}
          description={(
            <>
              <ChangeSummary previous={task.declaration.goal} change={pending.change} />
              <Callout>保留工作区和已有代码。旧验收报告、合入批准和人工测试结论仅供查阅，需按新要求重新验证。</Callout>
            </>
          )}
          onCancel={() => setPending(null)}
          onConfirm={async () => {
            if (disabledReason || pending.version !== task.version) {
              setError(disabledReason ?? "任务已更新，请按最新分工重新核对变更。");
              setPending(null);
              return;
            }
            setBusy(true);
            const result = await onSave(pending.change);
            setBusy(false);
            setPending(null);
            if (result.error) setError(result.error);
          }}
        />
      )}
    </details>
  );
}

export function RequirementRevision(props: RevisionProps) {
  const { task } = props;
  const latest = task.latest_requirement_change;
  const choices = availableProfiles(latest?.profile);
  const solo = task.work_items.length === 1 && !task.work_items[0].assignment
    && !["failed", "cancelled"].includes(task.work_items[0].state)
    && (task.declaration.acceptance_assets_ref.object_id === "reference-acceptance-r1" || !!latest);
  const developers = task.work_items.flatMap(({ assignment, state, goal }) =>
    assignment && assignment.key !== "integration" && !assignment.transferred_to && state !== "cancelled"
      ? [{ key: assignment.key, goal, paths: assignment.writable_paths, independent: !assignment.depends_on.length,
           planRevision: assignment.plan_revision }] : []);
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
      {choices.length > 0 && (developers.length > 0 || solo) && (task.state === "active" || task.state === "paused")
        && !task.ordinary_progress_closed && !task.cancellation && (
          <RevisionForm key={latest?.input_revision} {...props} developers={developers} choices={choices} />
        )}
    </>
  );
}
