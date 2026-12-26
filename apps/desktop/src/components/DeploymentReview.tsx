import { useEffect, useState } from "react";
import { parseUnifiedDiff } from "../lib/format";
import { useProjectPreview } from "../lib/preview";
import { useCommandAction } from "../lib/useCommandAction";
import type { CollaborationMode, EngineeringRef } from "../types";
import type { Hub } from "../useHub";
import type { AnalysisDetail, DeploymentAdoption, VerifiedDeploymentHandoff } from "./deploymentAnalysis";
import { BudgetFields, DevelopmentPolicies, validAmount, type DeploymentBudget, type PolicySelection } from "./DeploymentFields";
import { IconChevronDown } from "./Icons";
import { ActionButton, Callout, ErrorNotice, IdChip } from "./Primitives";
import { DeliveryDestination } from "./ProjectDeliveryFields";

function Findings({ handoff }: { handoff: VerifiedDeploymentHandoff }) {
  return (
    <div className="ch-section">
      <strong>{handoff.summary}</strong>
      {handoff.observed_refs.length > 0 && <div>已核对的记录　{handoff.observed_refs.join("、")}</div>}
      {(["findings", "unsupported"] as const).map(kind => handoff[kind].length > 0 && (
        <div className="ch-field" key={kind}>
          <strong>{kind === "findings" ? "分析发现与已核对的引用" : "暂不支持"}</strong>
          {handoff[kind].map((item, i) => (
            <div key={i}>
              <div>{item.description}</div>
              <div className="ch-btn-group">
                {item.evidence.map((ref, j) => (
                  <code key={j} className="ch-field-hint">{ref.path} · 第 {ref.start_line}–{ref.end_line} 行</code>
                ))}
              </div>
            </div>
          ))}
        </div>
      ))}
      <div>缺少的文件　{handoff.missing_files.join("、") || "无"}</div>
      {handoff.required_inputs.length > 0 && (
        <div className="ch-field">
          <strong>待提供的参数</strong>
          {handoff.required_inputs.map((input, i) => (
            <div key={i}>
              <code>{input.name}</code>{input.sensitive && "（敏感）"} · {input.purpose}
              <div className="ch-field-hint">提供方 · {input.provider}　缺少时的影响 · {input.impact}</div>
            </div>
          ))}
        </div>
      )}
      {handoff.questions.map((item, i) => (
        <div key={i} className="ch-field">
          <strong>待确认 · {item.question}</strong>
          {item.options.map((option, j) => <div key={j}>{option.choice} · {option.impact}</div>)}
        </div>
      ))}
      {handoff.checks_to_repeat.length > 0 && <div>需要复查　{handoff.checks_to_repeat.join("、")}</div>}
    </div>
  );
}

function FileDiff({ change }: { change: VerifiedDeploymentHandoff["proposed_changes"][number] }) {
  const [open, setOpen] = useState(false);
  return (
    <details className="ch-diff-file" onToggle={e => setOpen(e.currentTarget.open)}>
      <summary className="ch-diff-head">
        {change.base_digest ? "与原文件对比" : "查看新增内容"}<IconChevronDown size={13} />
      </summary>
      {open && (
        <div className="ch-diff-body">
          {parseUnifiedDiff(change.diff).lines.map((line, i) => (
            <div key={i} className={"ch-diff-line " + line.kind}>
              <span className="ch-diff-ln">{line.oldLine}</span>
              <span className="ch-diff-ln">{line.newLine}</span>
              <span className="ch-diff-code">{line.text}</span>
            </div>
          ))}
        </div>
      )}
    </details>
  );
}

export function DeploymentReview({ hub, route, source, detail, handoff, refresh }: {
  hub: Hub;
  route: string;
  source?: EngineeringRef;
  detail: AnalysisDetail;
  handoff: VerifiedDeploymentHandoff;
  refresh: () => void;
}) {
  const [paths, setPaths] = useState<string[]>([]);
  const [receipt, setReceipt] = useState<DeploymentAdoption>();
  const [adopting, setAdopting] = useState(false);
  const adoption = detail.adoption ?? receipt;
  const original = detail.source_ref;
  const sameSource = source?.object_id === original.object_id && source.revision === original.revision
    && source.digest === original.digest && source.authority === original.authority
    && source.digest_algorithm === original.digest_algorithm && source.kind === original.kind;
  const canChoose = !adoption && sameSource && detail.state === "succeeded";
  return (
    <>
      <Findings handoff={handoff} />
      <div className="ch-field">
        <strong>文件建议 · {handoff.proposed_changes.length} 项</strong>
        {canChoose && handoff.proposed_changes.length > 0 && (
          <span className="ch-field-hint">勾选需要交给开发修改的文件。</span>
        )}
        {handoff.proposed_changes.map(change => (
          <div key={change.path} className="ch-card-subtle ch-field">
            <label className="ch-btn-group">
              {canChoose && (
                <input type="checkbox" disabled={adopting} checked={paths.includes(change.path)}
                  onChange={e => setPaths(e.target.checked ? [...paths, change.path] : paths.filter(p => p !== change.path))} />
              )}
              <code>{change.path}</code>
              {adoption?.selected_paths.includes(change.path) && <span className="ch-code-tag">已交给开发</span>}
            </label>
            <div>{change.reason}</div>
            {change.base_digest && <div><IdChip label="原文件摘要" value={change.base_digest} /></div>}
            <FileDiff change={change} />
          </div>
        ))}
      </div>
      {adoption ? (
        <Callout tone="success" title={adoption.decision === "record_source" ? "已登记来源，未创建开发任务" : "已创建开发工作项"}>
          <div className="ch-btn-group">
            <IdChip label="采纳" value={adoption.adoption_id} />
            {adoption.task_id && <IdChip label="开发任务" value={adoption.task_id} />}
            {adoption.work_item_id && <IdChip label="工作项" value={adoption.work_item_id} />}
          </div>
        </Callout>
      ) : canChoose ? (
        <AdoptDeployment
          hub={hub}
          route={route}
          source={source}
          paths={paths}
          onSubmittingChange={setAdopting}
          onAdopted={value => { setReceipt(value); refresh(); }}
        />
      ) : <span className="ch-field-hint">{sameSource ? "分析尚未完成，完成后可采纳。" : "当前提交与分析来源不一致，请重新分析。"}</span>}
    </>
  );
}

function AdoptDeployment({ hub, route, source, paths, onAdopted, onSubmittingChange }: {
  hub: Hub;
  route: string;
  source: EngineeringRef;
  paths: string[];
  onAdopted: (value: DeploymentAdoption) => void;
  onSubmittingChange?: (submitting: boolean) => void;
}) {
  const defaults = hub.snapshot?.project.automation;
  const projectPreview = useProjectPreview(hub, source);
  const [title, setTitle] = useState("");
  const [goal, setGoal] = useState("");
  const [mode, setMode] = useState<CollaborationMode>(defaults?.default_collaboration_mode ?? "single");
  const [policies, setPolicies] = useState<PolicySelection>({
    human_test: defaults?.default_human_test ?? "disabled",
    skip_allowed: defaults?.default_human_test_skip_allowed ?? false,
  });
  const [budget, setBudget] = useState<DeploymentBudget>({
    amount: defaults?.default_budget_amount ?? "",
    currency: defaults?.default_budget_currency ?? "USD",
  });
  const adoptAction = useCommandAction(hub);
  const adoptLockKey = `deployment-adoption:${route}`;
  const adopting = adoptAction.isRunning("adopt");
  const adoptPending = adoptAction.pendingConflict
    && hub.pending.some(p => p.idempotency_key === adoptAction.pendingConflict?.idempotency_key)
    ? adoptAction.pendingConflict
    : null;

  useEffect(() => {
    onSubmittingChange?.(adopting);
    return () => { onSubmittingChange?.(false); };
  }, [adopting, onSubmittingChange]);

  const develop = paths.length > 0;
  const incomplete = !title.trim() || !goal.trim() || !validAmount(budget.amount) || !policies.human_test;
  const disabled = hub.whyCannot("project.manage", adoptLockKey) ?? hub.whyCannot("resource.read")
    ?? (develop ? hub.whyCannot("task.command") ?? hub.whyCannot("workspace.write") ?? hub.whyCannot("fact.archive")
      ?? (incomplete ? "请补全开发需求、人工测试要求和预算" : undefined) : undefined);

  async function submit() {
    if (adopting) return;
    const result = await adoptAction.run(
      route,
      {
        expected_source_ref: source,
        decision: develop ? "create_work_item" : "record_source",
        selected_paths: paths,
        development: develop ? {
          title: title.trim(),
          goal: goal.trim(),
          budget,
          human_test: policies.human_test,
          skip_allowed: policies.human_test === "required" ? !!policies.skip_allowed : false,
          resource_policy: "project-development",
          collaboration_mode: mode,
        } : null,
      },
      "POST",
      { actionKey: "adopt", lockKey: adoptLockKey },
    );
    if (result.ok && result.receipt) onAdopted(result.receipt.result as DeploymentAdoption);
  }

  return (
    <div className="ch-section">
      {develop ? (
        <>
          <strong>为选中的 {paths.length} 个文件另建开发工作项</strong>
          <label className="ch-field">
            <span className="ch-field-label">开发任务标题</span>
            <input className="ch-input ch-input-sm" maxLength={160} value={title} onChange={e => setTitle(e.target.value)} />
          </label>
          <label className="ch-field">
            <span className="ch-field-label">开发目标</span>
            <textarea className="ch-textarea" rows={3} maxLength={4096} value={goal} onChange={e => setGoal(e.target.value)}
              placeholder="说明如何修改选中的文件，以及要达到的效果" />
          </label>
          <DevelopmentPolicies
            settings={defaults}
            value={policies}
            onChange={setPolicies}
            preview={projectPreview.preview}
            acceptance={projectPreview.acceptance}
          />
          <BudgetFields label="开发预算上限" value={budget} onChange={setBudget} />
          {defaults && (
            <div className="ch-field ch-card-subtle">
              <span className="ch-field-label">合入分支 · {defaults.delivery_policy.target_branch ?? "仓库登记的分支"}</span>
              <DeliveryDestination hub={hub} settings={defaults} />
            </div>
          )}
          <label className="ch-field">
            <span className="ch-field-label">协作方式</span>
            <select className="ch-select ch-select-sm" value={mode} onChange={e => setMode(e.target.value as CollaborationMode)}>
              <option value="single">单 Agent 开发</option>
              <option value="multi">多 Agent 协作</option>
            </select>
          </label>
        </>
      ) : null}
      {adoptAction.error && (
        <ErrorNotice
          code={adoptAction.error}
          prefix="采纳失败"
          action={adoptPending ? (
            <ActionButton
              size="sm"
              disabled={!hub.connectedLive || hub.isBusy(`retry:${adoptPending.idempotency_key}`)}
              disabledReason={hub.whyCannot(undefined, `retry:${adoptPending.idempotency_key}`)}
              onClick={() => {
                void hub.retry(adoptPending).then(res => {
                  if (res.ok && res.receipt) {
                    adoptAction.clearError();
                    onAdopted(res.receipt.result as DeploymentAdoption);
                  } else if (res.error) {
                    adoptAction.setError(res.error);
                  }
                });
              }}
            >
              {hub.isBusy(`retry:${adoptPending.idempotency_key}`) ? "正在核对…" : "核对结果"}
            </ActionButton>
          ) : undefined}
        />
      )}
      <div>
        <ActionButton type="button" size="sm" variant={develop ? "primary" : "default"}
          disabled={!!disabled || adopting} disabledReason={disabled} onClick={() => void submit()}>
          {adopting ? "提交中…" : develop ? "将所选变更交给开发" : "仅登记来源"}
        </ActionButton>
      </div>
    </div>
  );
}
