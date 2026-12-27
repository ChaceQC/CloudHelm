import type { TaskTab } from "../../lib/navigation";
import { explainCode } from "../../lib/status";
import type { TaskBlocker } from "../../types";

export type MainTab = "overview" | "agent" | "verification" | "merge_resources";
export type TestSubTab = "formal" | "human";

export interface BlockerDescription {
  title: string;
  hint: string;
  target?: "agent" | "verification" | "human_test" | "merge_queue" | "operation";
  actionLabel?: string;
}

const TASK_BLOCKER_DESCRIPTIONS: Record<string, BlockerDescription> = {
  final_candidate_missing: {
    title: "尚未生成最终候选版本",
    hint: "请先完成开发并保存工作区候选版本，再提交至合并队列。",
    target: "agent",
    actionLabel: "前往开发与会话",
  },
  final_input_missing: {
    title: "尚未绑定本轮有效任务输入",
    hint: "请确认当前任务需求、源码与验收配置输入已就绪后再继续。",
    target: "agent",
    actionLabel: "前往开发与会话",
  },
  final_source_missing: {
    title: "尚未生成最终源码提交记录",
    hint: "请先将候选版本提交至合并队列完成代码集成。",
    target: "merge_queue",
    actionLabel: "前往合并队列",
  },
  project_integration_required: {
    title: "尚未通过项目合并队列完成集成合入",
    hint: "需要将候选版本提交到合并队列，通过最终构建验收并合入目标分支。",
    target: "merge_queue",
    actionLabel: "前往合并队列",
  },
  input_not_current: {
    title: "任务输入已更新，已有记录需重新核对",
    hint: "需求、代码起点或验收配置已变化，请确认最新输入并重新验收候选。",
    target: "merge_queue",
    actionLabel: "前往合并队列",
  },
  rework_unresolved: {
    title: "存在尚未关闭的阻塞返工项",
    hint: "请前往「开发与会话」查看返工详情，修复并提交新验证证据后关闭返工。",
    target: "agent",
    actionLabel: "前往开发与会话",
  },
  required_work_items_unaccepted: {
    title: "仍有必需工作项尚未确认接受",
    hint: "请在候选完成验收并合入后，在上方合入进度区逐项确认接受工作项。",
  },
  required_acceptance_unsatisfied: {
    title: "必需的正式验收检查尚未全部通过",
    hint: "请前往「验收与测试」查看未通过的检查项，修复后重新构建并验收。",
    target: "verification",
    actionLabel: "前往验收与测试",
  },
  evidence_not_applicable: {
    title: "已有验收证据不再适用于当前候选版本",
    hint: "代码或输入已更新，请前往「验收与测试」或合并队列重新执行正式验收。",
    target: "verification",
    actionLabel: "前往验收与测试",
  },
  writes_unsettled: {
    title: "仍有未结束或结果未确认的写入操作",
    hint: "请先核对相关后台操作是否已全部结束，确认后再继续推进。",
    target: "operation",
    actionLabel: "核对操作状态",
  },
  required_waits_unresolved: {
    title: "仍有未完成的必需等待项",
    hint: "请前往「开发与会话」查看正在等待的后台操作或协作回复。",
    target: "agent",
    actionLabel: "前往开发与会话",
  },
  human_test_gate_unresolved: {
    title: "尚未提交本轮人工测试结论",
    hint: "当前任务策略要求完成人工测试，请前往「验收与测试 → 人工测试」提交结论。",
    target: "human_test",
    actionLabel: "前往人工测试",
  },
  human_test_required: {
    title: "等待完成人工测试",
    hint: "请前往「验收与测试 → 人工测试」体验应用或核验产物并提交结论。",
    target: "human_test",
    actionLabel: "前往人工测试",
  },
  human_conclusion_missing: {
    title: "尚未记录人工测试结论",
    hint: "请由指定测试人员前往「验收与测试 → 人工测试」提交通过或修改意见。",
    target: "human_test",
    actionLabel: "前往人工测试",
  },
  human_test_not_current: {
    title: "已有人工测试结论不是基于最新合入版本",
    hint: "代码已更新，请前往「验收与测试 → 人工测试」基于最新候选重新测试。",
    target: "human_test",
    actionLabel: "前往人工测试",
  },
  human_skip_not_authorized_by_policy: {
    title: "当前任务策略不允许跳过人工测试",
    hint: "请由测试人员前往「验收与测试 → 人工测试」完成实测并提交结论。",
    target: "human_test",
    actionLabel: "前往人工测试",
  },
  human_conclusion_not_authorized: {
    title: "人工测试结论提交人未获授权",
    hint: "请由具备人工测试权限的成员前往「验收与测试 → 人工测试」重新提交结论。",
    target: "human_test",
    actionLabel: "前往人工测试",
  },
  task_has_active_agent_runs: {
    title: "仍有运行中的 Agent 会话轮次",
    hint: "请前往「开发与会话」等待当前轮次结束或先取消运行。",
    target: "agent",
    actionLabel: "前往开发与会话",
  },
  task_has_active_dev_environments: {
    title: "仍有尚未停止的托管开发环境",
    hint: "请先在工作区控制中停止运行中的开发环境。",
    target: "agent",
    actionLabel: "前往开发与会话",
  },
  task_has_active_previews: {
    title: "仍有尚未关闭的在线预览环境",
    hint: "请前往「验收与测试 → 人工测试」停止当前预览环境并等待释放完成。",
    target: "human_test",
    actionLabel: "前往人工测试",
  },
  task_has_active_human_tests: {
    title: "仍有进行中的人工测试轮次",
    hint: "请前往「验收与测试 → 人工测试」完成或取消当前测试轮次。",
    target: "human_test",
    actionLabel: "前往人工测试",
  },
  task_has_active_merge_queue: {
    title: "仍有活跃的合并队列条目",
    hint: "请前往合并队列等待条目完成合入或将其撤回。",
    target: "merge_queue",
    actionLabel: "前往合并队列",
  },
  task_has_unreleased_resources: {
    title: "仍有尚未释放的计算或存储资源",
    hint: "请先核对后台资源占用状态，确认相关进程已停止并回收。",
    target: "operation",
    actionLabel: "核对操作状态",
  },
  task_referenced_by_release: {
    title: "任务已被发布版本引用",
    hint: "已生成版本的任务记录需保留审计依据，无法直接删除。",
  },
};

export function describeBlocker(blocker: TaskBlocker): BlockerDescription {
  const direct = TASK_BLOCKER_DESCRIPTIONS[blocker.code];
  if (direct) return direct;
  const explained = explainCode(blocker.code);
  if (explained.title !== "操作未能完成" && explained.title !== blocker.code) {
    return {
      title: explained.title,
      hint: explained.hint ?? "请核对当前任务进度与后台状态后再继续。",
    };
  }
  return {
    title: "还有前置完成条件尚未满足",
    hint: "请结合上方合入进度、验收状态与人工测试结果完成对应步骤。",
  };
}

export function resolveMainTab(tab?: TaskTab): MainTab {
  if (!tab || tab === "overview") return "overview";
  if (tab === "human_test") return "verification";
  return tab;
}
