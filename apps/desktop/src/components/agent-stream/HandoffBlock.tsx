import { useState } from "react";
import type { AgentRunDetail } from "../../hub-contract.generated";
import type { AppNavigation } from "../../lib/navigation";
import { explainCode } from "../../lib/status";
import { useTaskMergeQueue } from "../../lib/useTaskMergeQueue";
import type { Task } from "../../types";
import type { Hub } from "../../useHub";
import { MarkdownView } from "../MarkdownView";
import { MergeEnqueueModal } from "../MergeEnqueueModal";
import { ActionButton, ErrorNotice, IdChip, StatusBadge } from "../Primitives";

function HandoffCandidateEnqueue({
  run,
  candidateOp,
  hub,
  task,
  nav,
}: {
  run: AgentRunDetail;
  candidateOp: string;
  hub: Hub;
  task: Task;
  nav: AppNavigation;
}) {
  const [enqueue, setEnqueue] = useState(false);
  const { view, error } = useTaskMergeQueue(hub, task);
  const candidate = view?.candidates.find(
    item => item.freeze_operation_id === candidateOp && item.binding.work_item_id === run.work_item_id,
  );
  const entry = view?.entries.find(
    item =>
      item.candidate.freeze_operation_id === candidateOp
      && item.candidate.binding.work_item_id === run.work_item_id
      && item.state !== "withdrawn",
  );

  return (
    <>
      <div className="ch-btn-group">
        {error && <ErrorNotice code={error} prefix="读取候选失败" />}
        {!view && !error && <span className="ch-muted">正在核对工作区保存的候选…</span>}
        {(candidate || entry) && (
          <IdChip value={candidate?.candidate_id ?? entry?.candidate.candidate_id} label="候选版本" />
        )}
        {entry ? (
          <>
            <StatusBadge value={entry.state} />
            <button
              type="button"
              className="ch-btn ch-btn-sm"
              onClick={() => nav.openMergeQueue(entry.entry_id, task.task_id)}
            >
              查看合入记录
            </button>
          </>
        ) : candidate ? (
          <ActionButton
            size="sm"
            variant="primary"
            disabled={!hub.can("candidate.submit")}
            disabledReason={hub.whyCannot("candidate.submit")}
            onClick={() => setEnqueue(true)}
          >
            加入合并队列
          </ActionButton>
        ) : view && (
          <span className="ch-muted">当前没有与这次操作匹配的有效候选，请核对候选操作和最新工作区。</span>
        )}
      </div>

      {enqueue && candidate && (
        <MergeEnqueueModal
          hub={hub}
          tasks={[task]}
          initialTaskId={task.task_id}
          initialCandidateId={candidate.candidate_id}
          close={() => setEnqueue(false)}
          onSuccess={id => nav.openMergeQueue(id, task.task_id)}
        />
      )}
    </>
  );
}

export function HandoffConversationBlock({
  run,
  hub,
  task,
  nav,
  onOpenOperation,
}: {
  run: AgentRunDetail;
  hub?: Hub;
  task?: Task;
  nav: AppNavigation;
  onOpenOperation: (operationId: string) => void;
}) {
  const handoff = run.handoff;
  if (!handoff) return null;
  const candidateOp = handoff.candidate_operation_id ?? null;

  return (
    <div className="ch-conv-block handoff">
      <div className="ch-conv-block-head">
        <strong>交接结论</strong>
        <div className="ch-row ch-row-wrap ch-gap-xs">
          <span className="ch-code-tag" title={handoff.reason}>
            {explainCode(handoff.reason).title}
          </span>
          {handoff.tool_calls != null && (
            <span className="ch-code-tag">工具调用 {handoff.tool_calls} 次</span>
          )}
          {handoff.repeated_feedback_calls != null && handoff.repeated_feedback_calls > 0 && (
            <span className="ch-code-tag">
              重复反馈 {handoff.repeated_feedback_calls}
              {handoff.max_no_progress_calls != null ? ` / ${handoff.max_no_progress_calls}` : ""}
            </span>
          )}
        </div>
      </div>

      <div className="ch-stack-sm">
        <div className="ch-stack-xs">
          <span className="ch-muted">结论摘要</span>
          <MarkdownView content={handoff.summary} />
        </div>
        <div className="ch-stack-xs">
          <span className="ch-muted">建议下一步</span>
          <MarkdownView content={handoff.next_action} />
        </div>
      </div>

      {(candidateOp || handoff.report_id) && (
        <div className="ch-row ch-row-wrap ch-gap-xs">
          {candidateOp && (
            <IdChip
              value={candidateOp}
              label="候选操作"
              onClick={() => onOpenOperation(candidateOp)}
              jumpTitle="查看候选版本生成记录"
            />
          )}
          {handoff.report_id && (
            <IdChip
              value={handoff.report_id}
              label="验收报告"
              onClick={() => nav.openVerification(run.task_id, handoff.report_id!)}
              jumpTitle="前往「验收与测试」查看报告详情"
            />
          )}
        </div>
      )}

      {candidateOp && hub && task && (
        <HandoffCandidateEnqueue run={run} candidateOp={candidateOp} hub={hub} task={task} nav={nav} />
      )}

      {handoff.findings && handoff.findings.length > 0 && (
        <div className="ch-stack-xs">
          <strong>审查发现 ({handoff.findings.length})</strong>
          {handoff.findings.map((finding, idx) => (
            <div key={`${finding.path}:${finding.line}:${idx}`} className="ch-card-subtle ch-stack-xs">
              <div className="ch-row ch-row-wrap ch-gap-xs">
                <StatusBadge value={finding.severity} />
                <span className="ch-code-inline">{finding.path}:{finding.line}</span>
                <strong>{finding.title}</strong>
              </div>
              <MarkdownView content={finding.reason} />
            </div>
          ))}
        </div>
      )}

      {handoff.uncovered && handoff.uncovered.length > 0 && (
        <div className="ch-stack-xs">
          <strong>未覆盖说明 ({handoff.uncovered.length})</strong>
          <ul className="ch-md-list">
            {handoff.uncovered.map((item, idx) => (
              <li key={idx}><MarkdownView content={item} /></li>
            ))}
          </ul>
        </div>
      )}
    </div>
  );
}
