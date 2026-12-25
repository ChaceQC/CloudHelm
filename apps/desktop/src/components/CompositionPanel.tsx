import { useState } from "react";
import { workItemName as itemName } from "../lib/format";
import type { CompositionView, Task, WorkItem } from "../types";
import type { CommandOutcome } from "../useHub";
import { ConfirmDialog } from "./ConfirmDialog";
import { IconRefresh } from "./Icons";
import { ActionButton, Callout, ErrorNotice, IdChip, StatusBadge } from "./Primitives";

type Choice = { key: string; item?: WorkItem; candidateId: string | null };
type CompositionProps = {
  task: Task; disabledReason?: string; onRefresh: () => void;
  onSave: (candidateIds: Record<string, string>) => Promise<CommandOutcome>;
  onInspect?: (workItemId: string) => void;
};

function buildDefaultSelection(choices: Choice[]): Record<string, string> {
  const initial: Record<string, string> = {};
  for (const { key, candidateId } of choices) {
    if (candidateId) initial[key] = candidateId;
  }
  return initial;
}

function CandidateSelection({ choices, disabledReason, onSave }: Pick<CompositionProps, "disabledReason" | "onSave"> & {
  choices: Choice[];
}) {
  // 每个工作项对应唯一有效候选时默认预选，换版后由父组件 key 重置
  const [selected, setSelected] = useState<Record<string, string>>(() => buildDefaultSelection(choices));
  const [confirming, setConfirming] = useState(false);
  const [busy, setBusy] = useState(false);
  const [queued, setQueued] = useState(false);
  const [error, setError] = useState("");
  const [dialogError, setDialogError] = useState("");

  const readyChoices = choices.filter(choice => Boolean(choice.candidateId));
  const selectedCount = choices.filter(({ key, candidateId }) => Boolean(candidateId && selected[key] === candidateId)).length;
  const allReadySelected = readyChoices.length > 0 && selectedCount === readyChoices.length;
  const missing = choices.filter(choice => !choice.candidateId).map(choice => itemName(choice.key));
  const reason = disabledReason ?? (missing.length ? `请等${missing.join("、")}提交有效候选`
    : choices.some(({ key, candidateId }) => selected[key] !== candidateId) ? "请逐项勾选本次使用的候选版本" : undefined);

  if (queued) return <Callout>组合请求已排队，请刷新查看结果。</Callout>;

  return (
    <div className="ch-card">
      <div className="ch-btn-group" style={{ justifyContent: "space-between", alignItems: "center" }}>
        <span style={{ fontSize: 12, fontWeight: 600 }}>
          联调候选版本（已选 {selectedCount} / {choices.length} 项）
        </span>
        <div className="ch-btn-group">
          <button
            type="button"
            className="ch-btn ch-btn-sm"
            disabled={!!disabledReason || readyChoices.length === 0 || allReadySelected}
            onClick={() => setSelected(buildDefaultSelection(choices))}
          >
            全选
          </button>
          <button
            type="button"
            className="ch-btn ch-btn-sm"
            disabled={!!disabledReason || selectedCount === 0}
            onClick={() => setSelected({})}
          >
            清空
          </button>
        </div>
      </div>

      {choices.map(({ key, item, candidateId }) => (
        <div className="ch-btn-group" key={key}>
          <label className="ch-check">
            <input
              type="checkbox"
              checked={Boolean(candidateId && selected[key] === candidateId)}
              disabled={!!disabledReason || !candidateId}
              onChange={event => {
                const next = { ...selected };
                if (event.target.checked && candidateId) next[key] = candidateId;
                else delete next[key];
                setSelected(next);
              }}
            />
            <strong>{itemName(key)}</strong>
            {candidateId ? <span className="ch-mono">{candidateId}</span>
              : <span>{item?.submitted_candidate_id
                ? (item.waiting_for.length ? "依赖候选已更新，请重新提交"
                  : item.state === "running" ? "工作项运行中，待重新确认候选"
                  : "原候选已过期，请重新提交")
                : "待提交候选"}</span>}
          </label>
          {item?.owner_session_id && <IdChip label="负责会话" value={item.owner_session_id} />}
          {!!item?.waiting_for.length && <span className="ch-muted">还在等{item.waiting_for.map(itemName).join("、")}</span>}
        </div>
      ))}

      <div className="ch-btn-group">
        <ActionButton
          variant="primary"
          disabled={!!reason}
          disabledReason={reason}
          onClick={() => { setError(""); setDialogError(""); setConfirming(true); }}
        >
          核对联调版本
        </ActionButton>
        <span className="ch-muted">{reason ?? "已默认预选各工作项最新有效候选，组合后将在集成工作区保存新候选。"}</span>
      </div>
      {error && <ErrorNotice code={error} prefix="组合候选" />}

      <ConfirmDialog
        open={confirming}
        title="确认用这些版本联调？"
        confirmLabel="确认组合"
        danger={false}
        busy={busy}
        confirmDisabled={!busy && Boolean(reason)}
        confirmDisabledReason={reason}
        description={(
          <div className="ch-form-stack" style={{ overflowWrap: "anywhere" }}>
            {choices.map(({ key }) => <div key={key}><strong>{itemName(key)}</strong>　<code>{selected[key]}</code></div>)}
            {dialogError && <ErrorNotice code={dialogError} prefix="组合候选失败" />}
          </div>
        )}
        onCancel={() => {
          if (!busy) {
            setDialogError("");
            setConfirming(false);
          }
        }}
        onConfirm={() => {
          if (busy || reason) return;
          setDialogError("");
          setError("");
          setBusy(true);
          void onSave(selected).then(result => {
            if (result.ok) {
              setConfirming(false);
              setSelected({});
              setQueued(result.receipt?.status === 202);
            } else {
              const msg = result.error || "组合候选提交失败，请重试";
              setDialogError(msg);
              setError(msg);
            }
          }).finally(() => {
            setBusy(false);
          });
        }}
      />
    </div>
  );
}

function CompositionResult({ result, stale, onInspect }: {
  result: CompositionView; stale: boolean; onInspect?: CompositionProps["onInspect"];
}) {
  return (
    <div className="ch-card">
      <div className="ch-btn-group">
        <strong>最近一次组合</strong>
        <StatusBadge value={result.state} />
        <span>输入 v{result.input_validity_revision} · 共同约定 v{result.contract_revision}</span>
        <IdChip label="起始提交" value={result.base_commit} />
        <IdChip label="集成工作区" value={result.workspace_id} />
        <IdChip label="操作" value={result.operation_id} />
      </div>
      {stale && <Callout tone="warn">原组合已过期。请按当前分工重新选择候选，再验证相关场景。</Callout>}
      {result.state === "queued" && <Callout>组合请求已排队，请等待平台保存集成候选后刷新查看。</Callout>}
      {result.state === "blocked" && <ErrorNotice tone="warn" code={result.code} prefix="组合未完成" />}
      {result.conflict_path && (
        <div className="ch-btn-group">
          <strong>涉及文件</strong><code>{result.conflict_path}</code>
          <span>由{result.conflict_owners.map(itemName).join("、")}修改，负责会话见下方来源。</span>
        </div>
      )}
      {result.state === "ready" && (
        <div className="ch-btn-group">
          <IdChip label={stale ? "原集成候选" : "集成候选"} value={result.candidate_id} full />
          <IdChip label="提交" value={result.candidate_commit} />
        </div>
      )}
      {result.sources.map(source => (
        <div key={source.key} className="ch-btn-group">
          <strong>{itemName(source.key)}</strong><IdChip label="候选" value={source.candidate_id} full />
          <span className="ch-muted">分工 v{source.plan_revision} · 共同约定 v{source.contract_revision}</span>
          <IdChip label="提交" value={source.candidate_commit} />
          <IdChip label="工作项" value={source.work_item_id} />
          <IdChip label="原工作区" value={source.workspace_id} />
          {source.owner_session_id ? <IdChip label="负责会话" value={source.owner_session_id} />
            : <span className="ch-muted">没有登记负责会话</span>}
          <ActionButton size="sm" aria-label={`查看${itemName(source.key)}工作区当前差异`} disabled={!onInspect}
            onClick={() => onInspect?.(source.work_item_id)}>
            查看当前差异
          </ActionButton>
        </div>
      ))}
    </div>
  );
}

export function CompositionPanel({ task, disabledReason, onSave, onRefresh, onInspect }: CompositionProps) {
  const integration = task.work_items.find(item => item.assignment?.key === "integration");
  const plan = integration?.assignment;
  if (!plan) return null;
  const choices = plan.depends_on.map(key => {
    const item = task.work_items.find(work => work.assignment?.key === key && !work.assignment.transferred_to
      && work.state !== "cancelled");
    const candidateId = item && ["submitted", "accepted"].includes(item.state) && !item.waiting_for.length
      ? item.submitted_candidate_id : null;
    return { key, item, candidateId };
  });
  const latest = task.latest_composition;
  const stale = !!latest && (latest.input_validity_revision !== task.input_validity_revision
    || latest.contract_revision !== plan.contract_revision || latest.base_commit !== plan.base_commit
    || (latest.state === "ready" && latest.candidate_id !== integration.submitted_candidate_id)
    || latest.sources.length !== choices.length || choices.some(({ key, item, candidateId }) => {
      const source = latest.sources.find(entry => entry.key === key);
      return source?.candidate_id !== candidateId || source.work_item_id !== item?.work_item_id
        || source.plan_revision !== item.assignment?.plan_revision;
    }));
  const reason = disabledReason ?? (task.state !== "active" || task.cancellation || task.ordinary_progress_closed
    ? "只能在任务进行中发起组合" : task.input_status !== "valid" ? "请先确认任务输入有效"
      : integration.state === "accepted" ? "集成工作项已接收" : undefined);
  // 任何一项换版后都清空并按新候选重新预选，避免沿用上一次选择。
  const selectionKey = JSON.stringify([task.input_validity_revision, task.control_revision, plan.plan_revision, latest?.operation_id,
    choices.map(({ key, item, candidateId }) => [key, item?.work_item_id, item?.assignment?.plan_revision, candidateId])]);
  return (
    <section className="ch-section" style={{ overflowWrap: "anywhere" }}>
      <div className="ch-section-head">
        <h3 className="ch-section-title">组合候选与联调</h3>
        <ActionButton size="sm" onClick={onRefresh}><IconRefresh size={12} />刷新组合</ActionButton>
      </div>
      {latest && <CompositionResult result={latest} stale={stale} onInspect={onInspect} />}
      {latest?.state !== "queued" && (latest?.state !== "ready" || stale) && (
        <CandidateSelection key={selectionKey} choices={choices} disabledReason={reason} onSave={onSave} />
      )}
    </section>
  );
}
