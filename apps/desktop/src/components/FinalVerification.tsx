import { useEffect, useRef } from "react";
import type { AppNavigation } from "../lib/navigation";
import type { MergeQueueView, Task } from "../types";
import type { Hub } from "../useHub";
import { ActionButton, IdChip } from "./Primitives";
import { CheckProgress, useProductCheck } from "./ProductCheck";

export function FinalVerification({ hub, view, task, nav, onMutated }: {
  hub: Hub; view: MergeQueueView; task: Task; nav: AppNavigation; onMutated: () => void;
}) {
  const { entry } = view;
  const check = useProductCheck(hub, task.task_id, entry.attempt_id);
  const { run, active } = check;
  const previous = useRef(false);
  useEffect(() => {
    if (previous.current && run && !active) onMutated();
    previous.current = active;
  }, [run?.state]);
  const reason = hub.whyCannot("operation.request") ?? hub.whyCannot("operation.query")
    ?? hub.whyCannot("candidate.submit") ?? hub.whyCannot("project.manage") ?? hub.whyCannot("fact.archive")
    ?? (active ? "正在执行，请等待原操作完成。" : run?.state === "unknown" ? "请先核对原操作。" : undefined);

  return <section className="ch-section">
    <div className="ch-section-head">
      <h3 className="ch-section-title">最终构建与正式验收</h3>
      <ActionButton type="button" variant="primary" disabled={!!reason} disabledReason={reason}
        onClick={() => void check.start("final-verifications", {
          entry_id: entry.entry_id, attempt_id: entry.attempt_id, expected_version: task.version,
        })}>{active ? "正在执行…" : "构建并验收"}</ActionButton>
    </div>
    <p className="ch-muted">使用当前集成提交构建三份镜像，在隔离环境依次检查基线、写入、重启后持久化和依赖中断。完成后请审查实际报告。</p>
    <CheckProgress check={check} />
    <div className="ch-btn-group">
      {run?.build_operation_id && <IdChip value={run.build_operation_id} label="最终构建"
        onClick={() => nav.openOperation({ kind: "build", ownerId: task.task_id, operationId: run.build_operation_id!, autoQuery: true })} />}
      {run?.report_id && <IdChip value={run.report_id} label="正式报告"
        onClick={() => nav.openVerification(task.task_id, run.report_id!)} />}
    </div>
  </section>;
}
