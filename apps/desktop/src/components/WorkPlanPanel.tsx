import { useEffect, useMemo, useRef, useState } from "react";
import type { AgentRunDetail, AgentSummary } from "../agent-contract.generated";
import { workItemName as roleName } from "../lib/format";
import type { DeploymentRequirements, SourceRevisionListView, Task, WorkAssignment, WorkItem } from "../types";
import type { CommandOptions, CommandOutcome, Hub } from "../useHub";
import { ConfirmDialog } from "./ConfirmDialog";
import { IconChevronDown } from "./Icons";
import { MarkdownView } from "./MarkdownView";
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
  dependsOnIds: number[];
  budgetLimit: string;
};
type Transfer = { from_key: string; to_key: string; path: string };
type Consolidation = { target_key: string; reason: string };
type FormProps<T> = { disabledReason?: string; onSave: (value: T, options?: CommandOptions) => Promise<CommandOutcome> };

const ASSIGNMENT_KEY_RE = /^[a-z][a-z0-9_-]{0,31}$/;
const POSITIVE_DECIMAL_RE = /^(?:0|[1-9]\d*)(?:\.\d+)?$/;
const MIN_DEVELOPERS = 2;
const MAX_DEVELOPERS = 8;

function extractTopLevelDirGlobs(paths: string[], treatBareAsDir = false): string[] {
  const seen = new Set<string>();
  const result: string[] = [];
  const add = (glob: string) => {
    if (!glob || seen.has(glob)) return;
    seen.add(glob);
    result.push(glob);
  };
  for (const raw of paths) {
    const clean = raw.trim().replace(/\\/g, "/").replace(/^\.\/+/, "").replace(/^\/+/, "").replace(/\/+$/, "");
    if (!clean || clean === "." || clean === "**" || clean === "*") continue;
    const parts = clean.split("/").filter(Boolean);
    const top = parts[0];
    if (!top || top === "." || top === ".." || top === ".git" || top.includes("*")) continue;
    if (parts.length >= 2) {
      add(`${top}/**`);
    } else if (treatBareAsDir && !top.includes(".")) {
      add(`${top}/**`);
    }
  }
  return result.sort((a, b) => a.localeCompare(b));
}

function initialDrafts(suggestion?: SuggestionPlan): DeveloperDraft[] {
  if (suggestion?.developers.length) {
    const idByKey = new Map<string, number>();
    suggestion.developers.forEach((item, index) => {
      idByKey.set(item.key, index + 1);
    });
    return suggestion.developers.map((item, index) => ({
      id: index + 1,
      key: item.key,
      goal: item.goal,
      deliverable: item.deliverable,
      globsText: item.writable_globs.join("\n"),
      dependsOnIds: (item.depends_on ?? [])
        .map(depKey => idByKey.get(depKey))
        .filter((depId): depId is number => depId !== undefined && depId !== index + 1),
      budgetLimit: item.budget_limit ?? "",
    }));
  }
  return [
    { id: 1, key: "work_1", goal: "", deliverable: "", globsText: "", dependsOnIds: [], budgetLimit: "" },
    { id: 2, key: "work_2", goal: "", deliverable: "", globsText: "", dependsOnIds: [], budgetLimit: "" },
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

function parseGlobLines(text: string): string[] {
  return text.split("\n").map(line => line.trim()).filter(Boolean);
}

function findDependencyCycleIds(drafts: DeveloperDraft[]): Set<number> {
  const depsById = new Map(drafts.map(d => [d.id, d.dependsOnIds]));
  const color = new Map<number, 0 | 1 | 2>(); // 0=unvisited, 1=visiting, 2=done
  const stack: number[] = [];
  const inCycle = new Set<number>();

  const dfs = (id: number) => {
    color.set(id, 1);
    stack.push(id);
    for (const next of depsById.get(id) ?? []) {
      if (!depsById.has(next)) continue;
      const state = color.get(next) ?? 0;
      if (state === 1) {
        const idx = stack.indexOf(next);
        if (idx >= 0) {
          for (let i = idx; i < stack.length; i += 1) inCycle.add(stack[i]);
        }
      } else if (state === 0) {
        dfs(next);
      }
    }
    stack.pop();
    color.set(id, 2);
  };

  for (const draft of drafts) {
    if ((color.get(draft.id) ?? 0) === 0) dfs(draft.id);
  }
  return inCycle;
}

function WorkPlanForm({
  suggestion,
  currency,
  expanding,
  lockKey,
  globHints,
  disabledReason,
  onSave,
}: FormProps<WorkPlanPayload> & {
  suggestion?: SuggestionPlan;
  currency: string;
  expanding: boolean;
  lockKey: string;
  globHints: string[];
}) {
  const [drafts, setDrafts] = useState<DeveloperDraft[]>(() => initialDrafts(suggestion));
  const [nextId, setNextId] = useState(() => (suggestion?.developers.length ?? 2) + 1);
  const [firstId, setFirstId] = useState(() => initialDrafts(suggestion)[0]?.id ?? 1);
  const [contract, setContract] = useState(() => suggestion?.contract ?? "");
  const [timeout, setTimeoutValue] = useState(() => String(suggestion?.reply_timeout_minutes ?? 30));
  const [rework, setRework] = useState(() => String(suggestion?.rework_limit ?? 3));
  const [edited, setEdited] = useState(false);
  const [submitting, setSubmitting] = useState(false);
  const [error, setError] = useState("");
  const [cardErrors, setCardErrors] = useState<Record<number, string[]>>({});
  const cardRefs = useRef<Record<number, HTMLDivElement | null>>({});

  const orderedDrafts = expanding
    ? [
      ...drafts.filter(item => item.id === firstId),
      ...drafts.filter(item => item.id !== firstId),
    ]
    : drafts;

  const updateDraft = (id: number, patch: Partial<DeveloperDraft>) => {
    setEdited(true);
    setDrafts(current => current.map(item => (item.id === id ? { ...item, ...patch } : item)));
    setCardErrors(prev => {
      if (!prev[id]) return prev;
      const next = { ...prev };
      delete next[id];
      return next;
    });
  };

  const toggleDependency = (draftId: number, depId: number, checked: boolean) => {
    setEdited(true);
    setDrafts(current => current.map(item => {
      if (item.id !== draftId) return item;
      const exists = item.dependsOnIds.includes(depId);
      const nextDeps = checked
        ? (exists ? item.dependsOnIds : [...item.dependsOnIds, depId])
        : item.dependsOnIds.filter(id => id !== depId);
      return { ...item, dependsOnIds: nextDeps };
    }));
    setCardErrors(prev => {
      if (!prev[draftId]) return prev;
      const next = { ...prev };
      delete next[draftId];
      return next;
    });
  };

  const toggleGlobHint = (draftId: number, glob: string) => {
    setEdited(true);
    setDrafts(current => current.map(item => {
      if (item.id !== draftId) return item;
      const lines = parseGlobLines(item.globsText);
      const nextLines = lines.includes(glob)
        ? lines.filter(line => line !== glob)
        : [...lines, glob];
      return { ...item, globsText: nextLines.join("\n") };
    }));
    setCardErrors(prev => {
      if (!prev[draftId]) return prev;
      const next = { ...prev };
      delete next[draftId];
      return next;
    });
  };

  const addDraft = () => {
    if (drafts.length >= MAX_DEVELOPERS) return;
    const id = nextId;
    setNextId(id + 1);
    setEdited(true);
    setDrafts(current => [
      ...current,
      { id, key: nextWorkKey(current), goal: "", deliverable: "", globsText: "", dependsOnIds: [], budgetLimit: "" },
    ]);
  };

  const removeDraft = (id: number) => {
    if (drafts.length <= MIN_DEVELOPERS) return;
    setEdited(true);
    setDrafts(current => {
      const remaining = current
        .filter(item => item.id !== id)
        .map(item => ({
          ...item,
          dependsOnIds: item.dependsOnIds.filter(depId => depId !== id),
        }));
      if (id === firstId && remaining[0]) setFirstId(remaining[0].id);
      return remaining;
    });
    setCardErrors(prev => {
      if (!prev[id]) return prev;
      const next = { ...prev };
      delete next[id];
      return next;
    });
  };

  const submit = async (event: React.FormEvent<HTMLFormElement>) => {
    event.preventDefault();
    if (disabledReason || submitting) return;

    const nextCardErrors: Record<number, string[]> = {};
    const addCardError = (id: number, msg: string) => {
      nextCardErrors[id] = [...(nextCardErrors[id] ?? []), msg];
    };

    const formProblems: string[] = [];
    const trimmedContract = contract.trim();
    if (!trimmedContract) formProblems.push("请填写接口约定。");

    const timeoutNum = Number(timeout);
    if (!Number.isInteger(timeoutNum) || timeoutNum < 1 || timeoutNum > 525600) {
      formProblems.push("等待回复提醒时间需为 1 至 525600 分钟的整数。");
    }
    const reworkNum = Number(rework);
    if (!Number.isInteger(reworkNum) || reworkNum < 2 || reworkNum > 128) {
      formProblems.push("重复返工提醒次数需为 2 至 128 的整数。");
    }
    if (orderedDrafts.length < MIN_DEVELOPERS || orderedDrafts.length > MAX_DEVELOPERS) {
      formProblems.push(`开发工作项数量需保持在 ${MIN_DEVELOPERS} 至 ${MAX_DEVELOPERS} 个之间。`);
    }

    const keyOwners = new Map<string, number[]>();
    const globOwners = new Map<string, number[]>();
    const keyById = new Map<number, string>();

    for (const draft of orderedDrafts) {
      const key = draft.key.trim();
      keyById.set(draft.id, key);
      if (!ASSIGNMENT_KEY_RE.test(key) || key === "integration") {
        addCardError(draft.id, "工作项标识需以小写字母开头，仅含小写字母、数字、连字符或下划线，且不能使用 integration。");
      } else {
        keyOwners.set(key, [...(keyOwners.get(key) ?? []), draft.id]);
      }

      if (!draft.goal.trim()) addCardError(draft.id, "请填写本工作项的目标。");
      if (!draft.deliverable.trim()) addCardError(draft.id, "请填写本工作项的交付物。");

      const writableGlobs = parseGlobLines(draft.globsText);
      if (writableGlobs.length === 0) {
        addCardError(draft.id, "请至少填写 1 条可写范围路径或 Glob 规则。");
      } else if (writableGlobs.length > 128) {
        addCardError(draft.id, `可写范围最多 128 条（当前 ${writableGlobs.length} 条）。`);
      }
      for (const glob of new Set(writableGlobs)) {
        globOwners.set(glob, [...(globOwners.get(glob) ?? []), draft.id]);
      }

      const trimmedBudget = draft.budgetLimit.trim();
      if (trimmedBudget && (!POSITIVE_DECIMAL_RE.test(trimmedBudget) || Number(trimmedBudget) <= 0)) {
        addCardError(draft.id, "预算上限须为大于 0 的数字，或留空沿用任务预算。");
      }
    }

    for (const [dupKey, ids] of keyOwners) {
      if (ids.length > 1) {
        for (const id of ids) addCardError(id, `工作项标识 "${dupKey}" 与其他卡片重复。`);
      }
    }

    for (const [dupGlob, ids] of globOwners) {
      if (ids.length > 1) {
        for (const id of ids) addCardError(id, `可写范围 "${dupGlob}" 与其他工作项重复，请避免范围重叠。`);
      }
    }

    const cycleIds = findDependencyCycleIds(orderedDrafts);
    for (const id of cycleIds) {
      addCardError(id, "工作项依赖存在循环，请取消相互依赖。");
    }

    const errorCardIds = Object.keys(nextCardErrors).map(Number);
    if (errorCardIds.length > 0 || formProblems.length > 0) {
      setCardErrors(nextCardErrors);
      const summaryParts = [...formProblems];
      if (errorCardIds.length > 0) {
        summaryParts.push(`有 ${errorCardIds.length} 张工作项卡片存在配置问题，请按红框提示修正。`);
      }
      setError(summaryParts.join(" "));
      const firstBadId = orderedDrafts.find(d => nextCardErrors[d.id])?.id;
      if (firstBadId !== undefined) {
        cardRefs.current[firstBadId]?.scrollIntoView({ behavior: "smooth", block: "nearest" });
      }
      return;
    }

    const items: WorkPlanPayload["developers"] = orderedDrafts.map(draft => {
      const dependsOn = draft.dependsOnIds
        .map(depId => keyById.get(depId))
        .filter((depKey): depKey is string => Boolean(depKey) && depKey !== draft.key.trim());
      return {
        key: draft.key.trim(),
        goal: draft.goal.trim(),
        deliverable: draft.deliverable.trim(),
        writable_globs: parseGlobLines(draft.globsText),
        depends_on: dependsOn,
        budget_limit: draft.budgetLimit.trim() || null,
      };
    });

    setCardErrors({});
    setError("");
    setSubmitting(true);
    try {
      const result = await onSave({
        contract: trimmedContract,
        developers: items,
        reply_timeout_minutes: timeoutNum,
        rework_limit: reworkNum,
      }, { lockKey });
      if (!result.ok) setError(result.error ?? "提交分工失败，请稍后重试");
    } finally {
      setSubmitting(false);
    }
  };

  return (
    <form className="ch-disclosure-body ch-form-stack" onSubmit={submit} noValidate>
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
          可写范围每行一条相对路径或 Glob 规则（如 src/api/**、web/**/*.tsx），不同工作项范围不能重叠。
        </span>
        <ActionButton size="sm" type="button" onClick={addDraft}
          disabled={drafts.length >= MAX_DEVELOPERS}
          disabledReason={drafts.length >= MAX_DEVELOPERS ? "最多配置 8 个开发工作项" : undefined}>
          + 添加工作项（{drafts.length}/{MAX_DEVELOPERS}）
        </ActionButton>
      </div>

      <div className="ch-form-row" style={{ gridTemplateColumns: "repeat(auto-fit, minmax(min(100%, 280px), 1fr))" }}>
        {orderedDrafts.map(draft => {
          const errorsForCard = cardErrors[draft.id] ?? [];
          const hasError = errorsForCard.length > 0;
          const ownGlobs = new Set(parseGlobLines(draft.globsText));
          const otherDrafts = orderedDrafts.filter(other => other.id !== draft.id);
          const otherClaimedGlobs = new Set(
            otherDrafts.flatMap(other => parseGlobLines(other.globsText)),
          );
          return (
            <div
              className={`ch-card ${hasError ? "ch-workplan-card-error" : ""}`}
              key={draft.id}
              ref={el => { cardRefs.current[draft.id] = el; }}
            >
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

              {hasError && (
                <div className="ch-workplan-error-list" role="alert">
                  {errorsForCard.map((msg, idx) => <div key={idx}>• {msg}</div>)}
                </div>
              )}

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

              <div className="ch-field">
                <span className="ch-field-label">可写范围（每行一条路径或 Glob）</span>
                <textarea className="ch-textarea ch-input-mono" rows={3} required spellCheck={false}
                  placeholder={"src/api/**\nshared/types.ts"}
                  value={draft.globsText} onChange={event => updateDraft(draft.id, { globsText: event.target.value })} />
                {globHints.length > 0 && (
                  <div className="ch-glob-chips" aria-label="快捷填入仓库目录">
                    {globHints.map(glob => {
                      const active = ownGlobs.has(glob);
                      const usedByOther = !active && otherClaimedGlobs.has(glob);
                      return (
                        <button
                          key={glob}
                          type="button"
                          className={`ch-preset-btn ch-mono ${active ? "active" : ""}`}
                          style={usedByOther ? { opacity: 0.55 } : undefined}
                          title={active ? "点击移除该规则" : usedByOther ? "已被其他工作项使用，点击仍可填入" : "点击添加到可写范围"}
                          onClick={() => toggleGlobHint(draft.id, glob)}
                        >
                          {active ? `✓ ${glob}` : `+ ${glob}`}
                        </button>
                      );
                    })}
                  </div>
                )}
              </div>

              <div className="ch-field">
                <span className="ch-field-label">前置依赖（勾选需先完成的工作项）</span>
                {otherDrafts.length === 0 ? (
                  <span className="ch-muted" style={{ fontSize: 12 }}>无其他工作项可选</span>
                ) : (
                  <div className="ch-depend-checks">
                    {otherDrafts.map(other => {
                      const otherKey = other.key.trim() || `work_${other.id}`;
                      const checked = draft.dependsOnIds.includes(other.id);
                      const label = roleName(otherKey);
                      return (
                        <label className="ch-depend-check-item" key={other.id}>
                          <input
                            type="checkbox"
                            checked={checked}
                            onChange={e => toggleDependency(draft.id, other.id, e.target.checked)}
                          />
                          <span>{label}</span>
                          {label !== otherKey && <span className="ch-muted ch-mono">({otherKey})</span>}
                        </label>
                      );
                    })}
                  </div>
                )}
              </div>

              <label className="ch-field">
                <span className="ch-field-label">预算上限（{currency}）</span>
                <input className="ch-input" inputMode="decimal" placeholder="沿用任务预算"
                  value={draft.budgetLimit} onChange={event => updateDraft(draft.id, { budgetLimit: event.target.value })} />
              </label>
            </div>
          );
        })}
      </div>

      {error && <ErrorNotice code={error} prefix="提交分工" />}
      <div className="ch-btn-group" style={{ justifyContent: "flex-end" }}>
        <ActionButton
          type="submit"
          variant="primary"
          disabled={submitting || !!disabledReason}
          disabledReason={submitting ? "正在提交分工…" : disabledReason}
        >
          {submitting
            ? "提交中…"
            : expanding ? "确认分工并增加开发项" : suggestion && !edited ? "确认建议并保存分工" : "确认接口并保存分工"}
        </ActionButton>
      </div>
    </form>
  );
}

function FileTransfer({ assignment, targets, lockKey, disabledReason, onSave }: FormProps<Transfer> & {
  assignment: WorkAssignment; targets: string[]; lockKey: string;
}) {
  const [transfer, setTransfer] = useState<Transfer | null>(null);
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState("");
  const globs = assignment.writable_globs;
  const reason = disabledReason ?? (globs.length <= 1
    ? "每个开发工作项至少要保留一条可写规则" : undefined);

  return (
    <>
      <ActionButton size="sm" disabled={busy || !!reason} disabledReason={busy ? "正在转交范围…" : reason} onClick={() => {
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
          onCancel={() => {
            if (!busy) {
              setError("");
              setTransfer(null);
            }
          }}
          onConfirm={() => {
            if (busy) return;
            if (reason) {
              setError(reason);
              return;
            }
            void (async () => {
              setBusy(true);
              setError("");
              try {
                const result = await onSave(transfer, { lockKey });
                if (result.ok) setTransfer(null);
                else setError(result.error ?? "转交可写范围失败，请稍后重试");
              } finally {
                setBusy(false);
              }
            })();
          }}
        />
      )}
    </>
  );
}

function ConsolidatePlan({ targets, lockKey, disabledReason, onSave }: FormProps<Consolidation> & {
  targets: string[]; lockKey: string;
}) {
  const [decision, setDecision] = useState<Consolidation | null>(null);
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState("");
  return (
    <>
      <ActionButton disabled={busy || !!disabledReason} disabledReason={busy ? "正在提交移交…" : disabledReason} onClick={() => {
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
          onCancel={() => {
            if (!busy) {
              setError("");
              setDecision(null);
            }
          }}
          onConfirm={() => {
            if (busy) return;
            if (disabledReason) {
              setError(disabledReason);
              return;
            }
            const reason = decision.reason.trim();
            if (!decision.target_key || !reason) {
              setError("请选择接手人并填写移交原因。");
              return;
            }
            void (async () => {
              setBusy(true);
              setError("");
              try {
                const result = await onSave({ target_key: decision.target_key, reason }, { lockKey });
                if (result.ok) setDecision(null);
                else setError(result.error ?? "移交工作失败，请稍后重试");
              } finally {
                setBusy(false);
              }
            })();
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
  onStart: (workItemId: string, options?: CommandOptions) => Promise<CommandOutcome>;
};

function Coordinator({ item, run, result, lockKey, disabledReason, onStart }: CoordinatorProps & {
  item: WorkItem; lockKey: string;
}) {
  const [starting, setStarting] = useState(false);
  const [error, setError] = useState("");
  const handoff = result?.value?.handoff;
  const reason = disabledReason ?? (item.assignment && item.state !== "blocked"
    ? "仅在集成工作项等待开发交付时才能请求返工建议" : undefined);
  return (
    <div className="ch-card" style={{ overflowWrap: "anywhere" }}>
      <div className="ch-btn-group">
        <ActionButton
          disabled={starting || !!reason}
          disabledReason={starting ? "正在启动协调 Agent…" : reason}
          onClick={() => {
            if (starting) return;
            void (async () => {
              setStarting(true);
              setError("");
              try {
                const outcome = await onStart(item.work_item_id, { lockKey });
                if (!outcome.ok) setError(outcome.error ?? "启动协调 Agent 失败");
              } finally {
                setStarting(false);
              }
            })();
          }}
        >
          {starting
            ? "启动中…"
            : item.assignment ? "请协调 Agent 查看进度并提出返工建议" : "请协调 Agent 建议分工"}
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
      {result?.value && !handoff && (
        run?.handoff_summary
          ? <MarkdownView content={run.handoff_summary} />
          : <span>本轮未返回协调建议，可展开运行详情查看原因。</span>
      )}
      {handoff && !(item.assignment && handoff.plan) && (
        <div className="ch-form-stack" style={{ gap: 6, overflowWrap: "anywhere" }}>
          <strong>{handoff.reason === "agent_human_decision_required" ? "需要你决定" : "协调 Agent 的建议"}</strong>
          {handoff.summary && <MarkdownView content={handoff.summary} />}
          {handoff.next_action && <MarkdownView content={handoff.next_action} />}
        </div>
      )}
    </div>
  );
}

export function WorkPlanPanel({
  hub, task, agent, coordinator, onTransfer, onExpand, onConsolidate, disabledReason, onSave,
}: FormProps<WorkPlanPayload> & {
  hub?: Hub;
  task: Task;
  agent?: AgentSummary;
  coordinator: CoordinatorProps;
  onTransfer: FormProps<Transfer>["onSave"];
  onExpand: FormProps<WorkPlanPayload>["onSave"];
  onConsolidate: FormProps<Consolidation>["onSave"];
}) {
  const currency = task.declaration.budget.currency;
  const integration = task.work_items.find(item => item.assignment?.key === "integration");
  const plan = integration?.assignment;
  const runningReason = agent?.sessions.some(session => session.runs.some(run => run.state === "queued" || run.state === "running"))
    ? "请等当前轮次结束后再调整分工" : undefined;

  const [repoDirGlobs, setRepoDirGlobs] = useState<string[]>([]);

  // 静默拉取项目源码目录结构，为可写范围提供一级目录快捷提示
  useEffect(() => {
    const actions = hub?.snapshot?.available_actions ?? [];
    const canInspectSource = Boolean(
      hub?.generation
      && actions.includes("resource.read")
      && actions.includes("project.manage"),
    );
    if (!hub || !canInspectSource || plan) return;
    let cancelled = false;
    const targetSourceId = task.declaration.source_ref.object_id;
    const targetCommit = task.declaration.source_ref.revision;
    const baseRevisions = `/api/projects/${encodeURIComponent(task.project_id)}/source-revisions`;
    void hub.query<SourceRevisionListView>(
      `${baseRevisions}?repository_id=${encodeURIComponent(targetSourceId)}`,
      () => !cancelled,
    ).then(list => {
      if (cancelled) return;
      const items = list.items ?? [];
      const matched = items.find(item => item.commit_sha === targetCommit) ?? items[0];
      if (!matched) return;
      return hub.postRead<DeploymentRequirements>(
        `${baseRevisions}/${encodeURIComponent(matched.source_revision_id)}/deployment-requirements`,
        {},
      ).then(req => {
        if (cancelled) return;
        const appGlobs = extractTopLevelDirGlobs(req.application_dirs ?? [], true);
        const fileGlobs = extractTopLevelDirGlobs([
          ...(req.deployment_files ?? []),
          ...(req.dependency_files ?? []),
        ], false);
        setRepoDirGlobs([...new Set([...appGlobs, ...fileGlobs])].sort((a, b) => a.localeCompare(b)));
      });
    }).catch(() => {});
    return () => { cancelled = true; };
  }, [hub, task.project_id, task.declaration.source_ref.object_id, plan]);

  const globHints = useMemo(() => {
    const localPaths: string[] = [];
    for (const item of agent?.work_items ?? []) {
      for (const p of item.capabilities.build_candidate_mutable_paths ?? []) {
        localPaths.push(p);
      }
    }
    for (const item of task.work_items) {
      for (const g of item.assignment?.writable_globs ?? []) localPaths.push(g);
    }
    for (const p of task.latest_requirement_change?.affected_paths ?? []) localPaths.push(p);
    for (const p of Object.keys(task.latest_composition?.file_owners ?? {})) localPaths.push(p);

    const extracted = extractTopLevelDirGlobs(localPaths, false);
    const merged = [...new Set([...repoDirGlobs, ...extracted])].sort((a, b) => a.localeCompare(b));
    return merged.slice(0, 16);
  }, [agent?.work_items, task.work_items, task.latest_requirement_change, task.latest_composition, repoDirGlobs]);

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
    const form = {
      currency,
      expanding,
      globHints,
      lockKey: `task:${task.task_id}:work-plan:${expanding ? "expand" : "save"}`,
      disabledReason: disabledReason ?? runningReason,
      onSave: expanding ? onExpand : onSave,
    };
    return (
      <>
        {expanding && <span className="ch-muted">
          可请协调 Agent 根据写入记录和剩余预算建议分工，也可手动增加开发项。任务剩余 {agent.budget.remaining_budget} {currency}。
          如给原开发者设置预算上限，需包含此前已用的 {work.budget.effective_budget_cost} {currency}。
        </span>}
        <Coordinator
          item={item}
          {...coordinator}
          result={result}
          lockKey={`task:${task.task_id}:work-plan:coordinator`}
          disabledReason={coordinator.disabledReason ?? runningReason}
        />
        {suggestion && (
          <details className="ch-disclosure" key={coordinator.run?.run_id} open>
            <summary><span>分工建议 · 确认前可调整</span><IconChevronDown size={14} /></summary>
            <WorkPlanForm {...form} suggestion={suggestion} />
          </details>
        )}
        <details className="ch-disclosure" open={!suggestion || undefined}>
          <summary>
            <span>{expanding ? "手动增加开发项" : "手动分工"}</span>
            {!expanding && <span className="ch-muted">单人开发可直接启动新会话</span>}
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

  // 已有分工直接展开展示，不再折叠隐藏「转交范围」等日常操作
  return (
    <div className="ch-form-stack">
      <div className="ch-section-head" style={{ flexWrap: "wrap" }}>
        <div style={{ display: "flex", alignItems: "center", gap: 8, flexWrap: "wrap" }}>
          <strong style={{ fontSize: 13 }}>当前分工 v{planRevision}</strong>
          <span className="ch-code-tag">接口约定 v{plan.contract_revision}</span>
          <span className="ch-muted" style={{ fontSize: 12 }}>
            等待回复 {plan.reply_timeout_minutes} 分钟提醒 · 重复返工 {plan.rework_limit} 次需确认
          </span>
        </div>
        {developerKeys.length > 1 && (
          <ConsolidatePlan
            key={planRevision}
            targets={developerKeys}
            lockKey={`task:${task.task_id}:work-plan:consolidate`}
            disabledReason={disabledReason ?? runningReason}
            onSave={onConsolidate}
          />
        )}
      </div>

      {agent && integration && (
        <Coordinator
          item={integration}
          {...coordinator}
          lockKey={`task:${task.task_id}:work-plan:coordinator`}
        />
      )}

      <div className="ch-btn-group">
        <IdChip label="起始提交" value={plan.base_commit} />
        <IdChip label="确认人" value={plan.confirmed_by} />
        <IdChip label="确认命令" value={plan.command_id} />
      </div>

      {plan.contract && (
        <div className="ch-card-subtle">
          <div className="ch-muted" style={{ fontSize: 12, marginBottom: 4 }}>接口约定</div>
          <MarkdownView content={plan.contract} />
        </div>
      )}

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
                <FileTransfer
                  key={assignment.plan_revision}
                  assignment={assignment}
                  targets={developerKeys.filter(key => key !== assignment.key)}
                  lockKey={`task:${task.task_id}:work-plan:transfer:${assignment.key}`}
                  disabledReason={disabledReason}
                  onSave={onTransfer}
                />
              )}
            </div>
            <KeyValueGrid items={[
              { label: "目标", value: item.goal ? <MarkdownView content={item.goal} /> : "—" },
              { label: "交付物", value: assignment.deliverable ? <MarkdownView content={assignment.deliverable} /> : "—" },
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
  );
}
