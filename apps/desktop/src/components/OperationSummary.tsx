import { ACTION_META } from "../lib/status";
import type { ProjectOperationKind, ProjectOperationOwnerKind, ProjectOperationSummary } from "../types";
import { IdChip, KeyValueGrid, TimeText } from "./Primitives";

export const KIND_LABELS: Record<ProjectOperationKind, string> = {
  build: "构建",
  final_check: "集成验收",
  release_check: "发布验证",
  merge: "合入",
  preview: "准备预览",
  preview_stop: "停止预览",
  storage: "工作盘",
  runner_warmup: "Runner 预热",
  workspace: "工作区",
  development: "开发环境",
  source: "源码导入",
  deployment: "部署",
  source_push: "代码推送",
  github_actions: "GitHub Actions",
  restart: "服务重启",
  backup: "数据备份",
  restore: "数据还原",
};

const OWNER_LABELS: Record<ProjectOperationOwnerKind, string> = {
  task: "所属任务",
  human_test: "人工测试会话",
  project: "所属项目",
  environment: "所属环境",
  incident: "所属故障",
};

export function OperationSummary({ item, openTask, openDelivery }: {
  item: ProjectOperationSummary;
  openTask: (taskId: string) => void;
  openDelivery?: (deliveryId: string) => void;
}) {
  return (
    <>
      {item.summary && <p className="ch-muted" style={{ margin: 0 }}>{item.summary}</p>}
      {item.owner_kind !== "task" && item.task_id && (
        <p className="ch-muted" style={{ margin: 0 }}>取消来源任务不会停止此操作。</p>
      )}
      <KeyValueGrid items={[
        { label: "操作 ID", value: <IdChip value={item.operation_id} /> },
        {
          label: OWNER_LABELS[item.owner_kind],
          value: <IdChip value={item.owner_id} onClick={item.owner_kind === "task" ? () => openTask(item.owner_id) : undefined} />,
        },
        ...(item.owner_kind !== "task" && item.task_id ? [{
          label: "来源任务", value: <IdChip value={item.task_id} onClick={() => openTask(item.task_id!)} />,
        }] : []),
        ...(item.delivery_id ? [{
          label: "所属交付",
          value: <IdChip value={item.delivery_id} onClick={openDelivery ? () => openDelivery(item.delivery_id!) : undefined} />,
        }] : []),
        ...(item.object_id ? [{
          label: "关联对象", value: <span>{item.object_name} <IdChip value={item.object_id} /></span>,
        }] : []),
        { label: "命令 ID", value: <IdChip value={item.command_id} /> },
        { label: "发起权限", value: ACTION_META[item.authorization_action]?.label ?? item.authorization_action },
        { label: "输入版本", value: <IdChip value={item.input_version} /> },
        ...(item.control_revision != null ? [{ label: "任务控制版本", value: String(item.control_revision) }] : []),
        ...(item.action ? [{ label: "动作", value: <span className="ch-code-inline">{item.action}</span> }] : []),
        ...(item.code ? [{ label: "结果码", value: <span className="ch-code-inline">{item.code}</span> }] : []),
        { label: "创建时间", value: <TimeText value={item.created_at} /> },
        ...(item.updated_at ? [{ label: "更新时间", value: <TimeText value={item.updated_at} /> }] : []),
      ]} />
    </>
  );
}
