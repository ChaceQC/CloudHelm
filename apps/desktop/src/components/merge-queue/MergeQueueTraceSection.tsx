import type { AppNavigation } from "../../lib/navigation";
import { mergeItemName } from "../../lib/useTaskMergeQueue";
import type { AcceptanceMode, MergeQueueView } from "../../types";
import { IconChevronDown } from "../Icons";
import { IdChip, JsonDrawer, KeyValueGrid, TimeText } from "../Primitives";

export function MergeQueueTraceSection({
  view,
  acceptanceMode,
  workItemId,
  taskRevs,
  isExpert,
  nav,
}: {
  view: MergeQueueView;
  acceptanceMode: AcceptanceMode;
  workItemId: string;
  taskRevs: {
    expected_version: number;
    expected_control_revision: number;
    expected_input_validity_revision: number;
  };
  isExpert: boolean;
  nav: AppNavigation;
}) {
  const { entry, attempt, composition } = view;

  return (
    <section className="ch-section">
      <details className="ch-disclosure" open={isExpert || undefined}>
        <summary>
          <span>技术追踪（哈希、修订、命令与组合来源）</span>
          <IconChevronDown size={14} />
        </summary>
        <div className="ch-disclosure-body ch-stack-lg">
          <KeyValueGrid
            items={[
              { label: "队列条目 ID", value: <IdChip value={entry.entry_id} /> },
              {
                label: "所属任务 ID",
                value: (
                  <IdChip
                    value={entry.task_id}
                    onClick={() => nav.openTask(entry.task_id, "overview")}
                    jumpTitle="打开所属任务"
                  />
                ),
              },
              { label: "任务版本与修订", value: `v${taskRevs.expected_version} · 控制 r${taskRevs.expected_control_revision} · 输入 r${taskRevs.expected_input_validity_revision}` },
              { label: "当前尝试 ID", value: <IdChip value={entry.attempt_id} /> },
              { label: composition ? "组合候选 ID" : "原始候选 ID", value: <IdChip value={entry.candidate.candidate_id} /> },
              { label: composition ? "组合提交 SHA" : "原始候选提交", value: <IdChip value={entry.candidate.candidate_commit} /> },
              { label: composition ? "集成工作项 ID" : "所属工作项 ID", value: <IdChip value={workItemId} /> },
              { label: "来源输入集", value: <IdChip value={entry.source_input_set_ref.object_id} /> },
              { label: "目标分支基线提交", value: <IdChip value={attempt?.base_commit} /> },
              { label: "最终集成候选 ID", value: <IdChip value={attempt?.snapshot?.candidate_id} /> },
              { label: "最终集成提交 SHA", value: <IdChip value={attempt?.snapshot?.candidate_commit} /> },
              {
                label: "已绑定验收报告",
                value: entry.verification_report_id ? (
                  <IdChip
                    value={entry.verification_report_id}
                    onClick={() => nav.openVerification(entry.task_id, entry.verification_report_id!)}
                    jumpTitle="查看该正式验收报告"
                  />
                ) : (acceptanceMode === "none" ? "无自动验收" : "尚未绑定"),
              },
              ...(entry.build_operation_id ? [{
                label: "已绑定构建操作",
                value: (
                  <IdChip
                    value={entry.build_operation_id}
                    onClick={() => nav.openOperation({
                      kind: "build",
                      ownerId: entry.task_id,
                      operationId: entry.build_operation_id!,
                      autoQuery: true,
                    })}
                    jumpTitle="查看该构建操作"
                  />
                ),
              }] : []),
              { label: "合入命令 ID", value: <IdChip value={entry.apply_command_id} /> },
              { label: "入队时间", value: <TimeText value={entry.created_at} /> },
            ]}
          />

          {composition && (
            <div className="ch-stack-sm">
              <div className="ch-section-head">
                <strong className="ch-field-label">多开发组合来源</strong>
                <IdChip label="组合操作" value={composition.operation_id} />
              </div>
              <div className="ch-btn-group">
                <IdChip label="起始提交" value={composition.base_commit} />
                <IdChip label="集成工作区" value={composition.workspace_id} />
                <span className="ch-muted">输入 r{composition.input_validity_revision} · 共同约定 v{composition.contract_revision}</span>
              </div>
              {composition.sources.map(source => (
                <div key={source.work_item_id} className="ch-card-subtle">
                  <div className="ch-btn-group">
                    <strong>{mergeItemName(source.key)}</strong>
                    <IdChip value={source.work_item_id} />
                    <span className="ch-muted">分工 v{source.plan_revision} · 共同约定 v{source.contract_revision}</span>
                  </div>
                  <div className="ch-btn-group">
                    <IdChip label="原始候选" value={source.candidate_id} />
                    <IdChip label="原始提交" value={source.candidate_commit} />
                    <IdChip label="原工作区" value={source.workspace_id} />
                    {source.owner_session_id && <IdChip label="负责会话" value={source.owner_session_id} />}
                  </div>
                </div>
              ))}
            </div>
          )}

          <JsonDrawer value={view} title="查看原始数据 JSON" />
        </div>
      </details>
    </section>
  );
}
