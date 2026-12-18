import { useEffect, useState } from "react";
import { codeOf, sessionChanged } from "../api";
import { buildOperationJump, type AppNavigation } from "../lib/navigation";
import { mergeItemName, useTaskMergeQueue } from "../lib/useTaskMergeQueue";
import type { MergeQueueEntry, MergeQueueView, Task, WorkItem } from "../types";
import type { Hub } from "../useHub";
import { IconChevronDown } from "./Icons";
import { MergeEnqueueModal } from "./MergeEnqueueModal";
import { ActionButton, Callout, ErrorNotice, IdChip, StatusBadge, TimeText } from "./Primitives";

function QueueStep({ hub, entry, task, nav }: {
  hub: Hub; entry: MergeQueueEntry; task: Task; nav: AppNavigation;
}) {
  const [detail, setDetail] = useState<MergeQueueView | null>(null);
  const [error, setError] = useState("");
  useEffect(() => {
    setError("");
    setDetail(null);
    if (entry.state !== "awaiting_evidence") return;
    let current = true;
    void hub.query<MergeQueueView>(`/api/merge-queue/${encodeURIComponent(entry.entry_id)}`, () => current)
      .then(setDetail)
      .catch(reason => { if (!sessionChanged(reason)) setError(codeOf(reason)); });
    return () => { current = false; };
  }, [entry]);

  let message = "前面的候选处理完后，系统会自动开始集成。";
  if (entry.state === "applying") message = "已提交合入请求，请等待目标分支更新并核对结果。";
  else if (entry.state === "preparing") message = "正在准备集成候选，请等待结果。";
  else if (task.control_revision !== entry.control_revision || task.input_validity_revision !== entry.input_validity_revision) {
    message = "排队的候选已过期，请撤回条目并根据当前输入重新保存候选。";
  } else if (entry.state === "conflict") message = "集成遇到冲突，请查看冲突文件，返工后再提交候选。";
  else if (entry.state === "awaiting_evidence") {
    if (!detail) message = "正在核对正式验收和人工审查记录…";
    else if (detail.review?.conclusion === "changes_requested") message = "审查人要求修改，请查看审查理由并安排返工。";
    else if (!detail.eligible_report_ids.length) message = "集成候选已生成，请在队首完成最终构建和正式验收。";
    else if (detail.review && detail.eligible_report_ids.includes(detail.review.verification_report_id)) {
      message = "已通过验收和人工审查，请核对最终提交并确认合入。";
    } else message = "正式验收已通过，请人工审查本次集成提交和报告。";
  }
  const action = <ActionButton size="sm" onClick={() => nav.openMergeQueue(entry.entry_id, entry.task_id)}>查看队列条目</ActionButton>;
  return error ? <ErrorNotice code={error} prefix="核对合入进度失败" action={action} />
    : <Callout title="下一步" action={action}>{message}</Callout>;
}

export function MergeTaskProgress({ hub, task, nav, onAccept }: {
  hub: Hub; task: Task; nav: AppNavigation; onAccept: (item: WorkItem) => void;
}) {
  const { view, available, merged, acceptances, error } = useTaskMergeQueue(hub, task);
  const [enqueue, setEnqueue] = useState(false);
  if (error) return <ErrorNotice code={error} prefix="读取本任务的合入记录失败" />;
  if (!view) return <span className="ch-muted">正在核对合入记录…</span>;

  const active = view.entries.filter(e => !["merged", "withdrawn"].includes(e.state)).at(-1);
  const pending = task.blockers.find(b => b.object_kind === "operation")?.object_id;
  const selected = merged.find(entry => entry.verification_report_id === view.selected_report_id);
  const toAccept = acceptances.filter(({ entry }) => entry.verification_report_id === view.selected_report_id);
  const openAgent = () => nav.openTask(task.task_id, "agent");
  let step;
  if (task.state === "active" && !task.ordinary_progress_closed && !task.cancellation && task.blockers.length) {
    if (task.input_status !== "valid") {
      step = <Callout title="下一步" action={<ActionButton size="sm" onClick={openAgent}>查看工作区</ActionButton>}>
        任务输入发生变化，请先核对工作区和当前输入。
      </Callout>;
    } else if (active) {
      step = <QueueStep hub={hub} entry={active} task={task} nav={nav} />;
    } else if (pending) {
      const open = pending.startsWith("workspace-") ? openAgent
        : () => nav.openOperation(buildOperationJump(pending, { taskId: task.task_id }));
      step = <Callout title="下一步" action={<ActionButton size="sm" onClick={open}>核对操作</ActionButton>}>
        仍有操作没有结束，请先核对原操作的结果。
      </Callout>;
    } else if (task.blockers.some(b => b.code === "rework_unresolved")) {
      step = <Callout title="下一步" action={<ActionButton size="sm" onClick={openAgent}>查看返工</ActionButton>}>
        有尚未解决的返工要求，请查看反馈并完成修改。
      </Callout>;
    } else if (toAccept.length) {
      step = <Callout title="下一步">
        正式报告已选用，请逐项核对本次合入的结果。
        <div className="ch-btn-group">
          {toAccept.map(({ item }) => (
            <ActionButton key={item.work_item_id} size="sm" title={item.goal} disabled={!hub.can("task.command")}
              disabledReason={hub.whyCannot("task.command")} onClick={() => onAccept(item)}>
              接受{mergeItemName(item.assignment?.key)}
            </ActionButton>
          ))}
        </div>
      </Callout>;
    } else if (!selected && merged.length) {
      step = <Callout title="下一步" action={<ActionButton size="sm"
        onClick={() => nav.openVerification(task.task_id, merged[0].verification_report_id!)}>查看合入报告</ActionButton>}>
        候选已合入，请核对并选用本次合入的正式验收报告。
      </Callout>;
    } else if (available.length) {
      step = <Callout title="下一步" action={<ActionButton size="sm" variant="primary"
        disabled={!hub.can("candidate.submit")} disabledReason={hub.whyCannot("candidate.submit")} onClick={() => setEnqueue(true)}>
        加入合并队列
      </ActionButton>}>{task.latest_composition
        ? "组合候选已保存，请核对各工作项的来源后一起入队。"
        : "工作区已保存候选，请选择要集成的版本。"}</Callout>;
    } else if (selected && task.blockers.some(b => b.code.startsWith("human_test"))) {
      step = <Callout title="下一步" action={<ActionButton size="sm" onClick={() => nav.openTask(task.task_id, "human_test")}>人工测试</ActionButton>}>
        此任务要求人工测试，请核对最终版本并提交测试结论。
      </Callout>;
    } else {
      step = <Callout title="下一步" action={<ActionButton size="sm" onClick={openAgent}>查看 Agent 进度</ActionButton>}>
        {selected ? "请核对尚未完成的工作项和等待记录。"
          : task.work_items.some(work => work.assignment?.key === "integration")
            ? "请在「Agent 推进」中核对各工作项提交的候选，选择要一起联调的版本。"
            : "请先完成工作项开发，并由开发 Agent 保存当前工作区的候选版本。"}
      </Callout>;
    }
  }

  return (
    <>
      {step}
      {view.entries.length > 0 && (
        <details className="ch-disclosure">
          <summary><span>合入历史与当前队列（最近 {view.entries.length} 条）</span><IconChevronDown size={14} /></summary>
          {view.entries.map(entry => (
            <div key={entry.entry_id} className="ch-work-item-row">
              <div className="ch-btn-group">
                <StatusBadge value={entry.state} />
                <TimeText value={entry.created_at} />
                <IdChip value={entry.candidate.candidate_commit} label="原始提交" />
                {entry.verification_report_id && <IdChip value={entry.verification_report_id} label="报告"
                  onClick={() => nav.openVerification(task.task_id, entry.verification_report_id!)} jumpTitle="查看合入报告" />}
              </div>
              <ActionButton size="sm" onClick={() => nav.openMergeQueue(entry.entry_id, task.task_id)}>查看记录</ActionButton>
            </div>
          ))}
        </details>
      )}
      {enqueue && <MergeEnqueueModal hub={hub} tasks={[task]} initialTaskId={task.task_id}
        close={() => setEnqueue(false)} onSuccess={id => nav.openMergeQueue(id, task.task_id)} />}
    </>
  );
}
