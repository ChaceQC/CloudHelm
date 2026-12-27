export type Tone = "neutral" | "info" | "success" | "warn" | "danger";

export type StatusDomain = "common" | "task" | "run" | "operation" | "deployment" | "review" | "incident" | "config";

export interface StatusInfo {
  label: string;
  tone: Tone;
}

export const STATUS_META: Record<string, StatusInfo> = {
  // Connection
  disconnected: { label: "未连接", tone: "neutral" },
  connecting: { label: "连接中", tone: "info" },
  syncing: { label: "同步中", tone: "info" },
  live: { label: "实时同步", tone: "success" },
  offline: { label: "离线 · 只读", tone: "warn" },
  revoked: { label: "登录已失效", tone: "danger" },
  forbidden: { label: "无权访问项目", tone: "danger" },
  incompatible: { label: "协议不兼容", tone: "danger" },

  // Task & WorkItem
  draft: { label: "草稿", tone: "neutral" },
  active: { label: "进行中", tone: "info" },
  paused: { label: "已暂停", tone: "warn" },
  waiting_input: { label: "等待输入", tone: "warn" },
  pending: { label: "待处理", tone: "neutral" },
  ready: { label: "已就绪", tone: "info" },
  running: { label: "推进中", tone: "info" },
  blocked: { label: "已阻塞", tone: "warn" },
  submitted: { label: "已提交", tone: "info" },
  accepted: { label: "已接收", tone: "info" },
  registered: { label: "已登记", tone: "success" },
  completed: { label: "已完成", tone: "success" },
  failed: { label: "失败", tone: "danger" },
  cancelled: { label: "已取消", tone: "neutral" },
  cancellation_requested: { label: "取消已请求", tone: "warn" },
  cancel_requested: { label: "等待停止确认", tone: "warn" },
  suspended: { label: "已暂停", tone: "warn" },
  disabled: { label: "已停用", tone: "neutral" },
  disposed: { label: "已销毁", tone: "neutral" },
  closed_unstarted: { label: "未启动已关闭", tone: "neutral" },
  ended_reconciled: { label: "已核对结束", tone: "success" },
  safely_stopped: { label: "已停止", tone: "neutral" },

  // Input validity
  valid: { label: "有效", tone: "success" },
  needs_review: { label: "需复核", tone: "warn" },
  superseded: { label: "已替代", tone: "neutral" },
  open: { label: "待修复", tone: "warn" },
  resolved: { label: "已解决", tone: "success" },
  blocking: { label: "阻塞", tone: "danger" },
  advisory: { label: "建议", tone: "info" },
  handoff_pending: { label: "等待接管", tone: "info" },
  human_owned: { label: "人工接管中", tone: "warn" },
  return_pending: { label: "等待交还", tone: "info" },
  agent_owned: { label: "Agent 处理中", tone: "info" },

  // Agent Session, Run, Wait, Request
  idle: { label: "空闲", tone: "neutral" },
  queued: { label: "排队中", tone: "info" },
  interrupted: { label: "已中断", tone: "warn" },
  waiting: { label: "等待中", tone: "warn" },
  satisfied: { label: "已完成", tone: "success" },
  closed: { label: "已关闭", tone: "neutral" },
  observed: { label: "已记录", tone: "success" },
  unknown: { label: "结果待核对", tone: "warn" },
  proposal_resolved: { label: "提案已处理", tone: "success" },

  // Human Test & Verification
  preparing: { label: "准备中", tone: "info" },
  awaiting_human: { label: "等待测试", tone: "warn" },
  testing: { label: "人工测试中", tone: "info" },
  expired: { label: "已过期", tone: "neutral" },
  passed: { label: "通过", tone: "success" },
  changes_requested: { label: "需修改", tone: "warn" },
  skipped: { label: "已跳过", tone: "neutral" },
  not_run: { label: "未执行", tone: "neutral" },

  // Merge Queue & Integration Review
  awaiting_evidence: { label: "等待验收", tone: "info" },
  applying: { label: "正在合入", tone: "info" },
  merged: { label: "已合入", tone: "success" },
  conflict: { label: "合并冲突", tone: "danger" },
  withdrawn: { label: "已撤回", tone: "neutral" },
  prepared: { label: "已生成集成候选", tone: "info" },
  approved: { label: "已批准", tone: "success" },

  // Delivery & Deployment
  approval_pending: { label: "待批准", tone: "warn" },
  awaiting_remote_agent: { label: "等待节点执行", tone: "info" },
  execution_registered: { label: "正在部署", tone: "info" },
  needs_reconciliation: { label: "结果待核对", tone: "warn" },
  succeeded: { label: "已完成", tone: "success" },
  failed_known: { label: "执行失败", tone: "danger" },
  partially_applied: { label: "部分服务未完成", tone: "warn" },
  closeout_pending: { label: "待确认收尾", tone: "warn" },
  closed_retained: { label: "已停止（数据保留）", tone: "neutral" },
  awaiting_hub: { label: "待 Hub 确认交还", tone: "warn" },
  awaiting_local: { label: "待目标机确认交还", tone: "info" },
  handed_back: { label: "控制权已交还", tone: "success" },

  // Environment / Observation / Services
  missing: { label: "尚未上报", tone: "neutral" },
  current: { label: "状态最新", tone: "success" },
  stale: { label: "上报已过期", tone: "warn" },
  executor_takeover_pending: { label: "等待新执行器采集", tone: "warn" },
  stopped: { label: "已停止", tone: "neutral" },
  healthy: { label: "运行正常", tone: "success" },
  degraded: { label: "部分降级", tone: "warn" },
  online: { label: "在线", tone: "success" },
  never_observed: { label: "尚未连上", tone: "neutral" },
  inconclusive: { label: "结论待定", tone: "warn" },
  effective: { label: "已确认撤销", tone: "success" },
  effective_late: { label: "已确认（超时后完成）", tone: "warn" },
  pending_time_unknown: { label: "待确认", tone: "warn" },
  timed_out: { label: "待确认（已超时）", tone: "danger" },
  deleted: { label: "已删除", tone: "neutral" },
  investigating: { label: "排查中", tone: "warn" },
  observing: { label: "观察中", tone: "info" },
  configured: { label: "已配置", tone: "success" },
  uninitialized: { label: "尚未部署", tone: "neutral" },
  not_deployed: { label: "尚未部署", tone: "neutral" },
  confirmed: { label: "已确认生效", tone: "success" },
  mixed: { label: "混合版本", tone: "warn" },
  matched: { label: "与确认版本一致", tone: "success" },
  retained: { label: "按计划保留", tone: "info" },
  transitioning: { label: "正在切换", tone: "info" },
  partial_interrupted: { label: "部分服务更新后中断", tone: "warn" },
  drifted: { label: "计划外变动", tone: "danger" },
  unverified: { label: "来源待核实", tone: "warn" },
  pending_first_sample: { label: "等待首轮样本", tone: "info" },
  gap: { label: "监测缺口", tone: "warn" },
  issued: { label: "已发许可", tone: "info" },
  invalidated: { label: "计划已失效", tone: "neutral" },
  not_started: { label: "未开始", tone: "neutral" },
  waiting_action: { label: "等待处置执行", tone: "info" },
  waiting_observation: { label: "等待恢复观察", tone: "info" },
  waiting_human: { label: "等待人工处理", tone: "warn" },
  recovered: { label: "已恢复", tone: "success" },
  delivered: { label: "已送达", tone: "success" },
  suppressed: { label: "已停发", tone: "neutral" },
  in_progress: { label: "执行中", tone: "info" },
  retryable_failed: { label: "失败待重试", tone: "warn" },
  query_pending: { label: "回查中", tone: "info" },
  manual_required: { label: "待人工核对", tone: "warn" },
  manual_confirmed: { label: "人工确认送达", tone: "success" },
  manual_failed: { label: "人工标记失败", tone: "danger" },

  // 发布验证、配置预览与自动交付
  cleanup: { label: "清理资源中", tone: "info" },
  finished: { label: "已结束", tone: "success" },
  reused: { label: "沿用已有配置", tone: "success" },
  defaulted: { label: "使用默认值", tone: "info" },
  invalid: { label: "校验不通过", tone: "danger" },
  confirmation_required: { label: "需确认授权", tone: "warn" },
  unmounted: { label: "不挂载", tone: "neutral" },
  waiting_user: { label: "等待人工处理", tone: "warn" },
  waiting_external: { label: "等待外部执行", tone: "info" },
  source_revision: { label: "已有源码提交", tone: "info" },
  task_merge: { label: "开发任务合入", tone: "info" },
  environment_config: { label: "环境配置问题", tone: "warn" },
  node_or_capacity: { label: "节点或容量问题", tone: "warn" },
  repository_code: { label: "仓库代码问题", tone: "danger" },
};

export const PROBE_SOURCE_LABELS: Record<string, string> = {
  internal_http: "机内 HTTP · Remote Agent",
  external_http: "机外 HTTP · Hub Worker",
  internal_tcp: "机内 TCP · Remote Agent",
  external_tcp: "机外 TCP · Hub Worker",
};

export const INCIDENT_SOURCE_LABELS: Record<string, string> = {
  internal_http: "机内 HTTP 探测",
  external_http: "机外 HTTP 探测",
  internal_tcp: "机内 TCP 探测",
  external_tcp: "机外 TCP 探测",
  drift: "版本核对",
  container: "容器运行状态",
};

export const NOTIFICATION_CHANNEL_TYPE_LABELS: Record<string, string> = {
  webhook: "通用 Webhook",
  slack: "Slack",
  feishu: "飞书机器人",
  dingtalk: "钉钉机器人",
  wecom: "企业微信机器人",
  email_smtp: "邮件 (SMTP)",
};

export const NOTIFICATION_SIGNING_MODE_LABELS: Record<string, string> = {
  none: "无签名",
  hmac_sha256: "HMAC-SHA256",
  feishu_v2: "飞书 v2 签名",
  dingtalk_v2: "钉钉 v2 签名",
};

export const PROBE_GAP_REASON_LABELS: Record<string, string> = {
  missed_window: "错过采样窗口",
  node_unreachable: "目标节点失联",
  sampler_error: "采样器执行异常",
  worker_restart: "后台 Worker 重启",
  executor_changed: "执行器实例已切换",
  policy_disabled: "探针策略已停用",
  expired: "探测任务已过期",
};

export const NOTIFICATION_CHANGE_LABELS: Record<string, string> = {
  opened: "新故障",
  escalated: "升级通知",
  resolved: "业务已恢复",
  closed: "故障已关闭",
  remediation_stopped: "自动处置已停止",
};

export const NOTIFICATION_SUPPRESSION_LABELS: Record<string, string> = {
  silenced: "处于静默期",
  cooldown: "同类故障冷却中",
  incident_recovered: "业务已恢复，停止继续发送",
  incident_acknowledged: "已人工确认，停止继续发送",
  channel_disabled: "告警渠道已停用或不可用",
};

export const NOTIFICATION_ESCALATION_LABELS: Record<string, string> = {
  delivery_failed: "原通知发送失败，升级至备用接收人",
  ack_timeout: "超时无人确认，升级至备用接收人",
  manual_failed: "人工标记发送失败，升级至备用接收人",
};

export const NOTIFICATION_RECONCILIATION_LABELS: Record<string, string> = {
  none: "无需核对",
  query_pending: "正在向渠道回查",
  manual_required: "待人工核对送达结果",
  manual_confirmed: "人工已确认送达",
  manual_failed: "人工已标记失败",
};

export const NOTIFICATION_ATTEMPT_KIND_LABELS: Record<string, string> = {
  send: "发送通知",
  query: "渠道回查",
  manual_resolve: "人工核对",
};

export const NOTIFICATION_ATTEMPT_OUTCOME_LABELS: Record<string, string> = {
  in_progress: "执行中",
  delivered: "已送达",
  retryable_failed: "失败（待重试）",
  failed: "发送失败",
  unknown: "送达情况未知",
  suppressed: "已停发",
  manual_confirmed: "人工确认已送达",
  manual_failed: "人工标记发送失败",
};

export const INCIDENT_RESPONSE_KIND_LABELS: Record<string, string> = {
  investigation: "只读调查",
  restart: "服务重启",
  rollback: "应用回滚",
  restore: "数据恢复",
  repair: "代码修复",
  backmerge: "回合并主分支",
};

export const INCIDENT_RESPONSE_ORIGIN_LABELS: Record<string, string> = {
  manual: "人工发起",
  automatic: "自动触发",
};

export const INCIDENT_REMEDIATION_STATUS_LABELS: Record<string, string> = {
  active: "自动处置进行中",
  waiting_action: "等待处置动作结束",
  waiting_observation: "等待恢复观察",
  waiting_human: "等待人工处理",
  stopped: "自动处置已停止",
  recovered: "业务已恢复",
};

export const INVESTIGATION_ACTION_LABELS: Record<string, string> = {
  request_restart: "建议重启服务",
  request_rollback: "建议回滚版本",
  request_repair: "建议发起修复",
  inspect: "建议排查详情",
  inspect_entry: "建议检查入口配置",
};

export const TASK_STAGE_LABELS: Record<string, string> = {
  starting: "正在启动",
  planning: "自动拆分分工",
  developing: "自动开发中",
  composing: "自动组合代码",
  verifying: "构建与验收中",
  merging: "自动合入中",
  completing: "自动完成中",
  preparing_release: "准备发布中",
  needs_attention: "需要你处理",
  done: "已完成",
};

export const TASK_ATTENTION_LABELS: Record<string, string> = {
  paused: "任务已暂停",
  cancelling: "正在取消",
  failed: "执行失败",
  human_decision: "需求待你拍板",
  human_handoff: "人工接管中",
  human_test: "等待人工测试",
  budget_exhausted: "预算已用尽",
  rework_limit: "自动返工达上限",
  merge_conflict: "合并冲突待处理",
  input_review: "输入待复核",
  operation_unknown: "操作结果待核对",
  blocked: "流程已暂停",
};

export const DELIVERY_KIND_LABELS: Record<"release" | "configuration" | "environment" | "plan", string> = {
  release: "Release",
  configuration: "配置修订",
  environment: "环境",
  plan: "部署计划",
};

export const DOMAIN_STATUS_META: Partial<Record<StatusDomain, Record<string, StatusInfo>>> = {
  deployment: {
    succeeded: { label: "部署成功", tone: "success" },
  },
  review: {
    approved: { label: "审查通过", tone: "success" },
  },
  incident: {
    resolved: { label: "已恢复", tone: "success" },
    closed: { label: "已关闭", tone: "neutral" },
  },
  run: {
    succeeded: { label: "已完成", tone: "success" },
  },
  operation: {
    succeeded: { label: "已完成", tone: "success" },
  },
  config: {
    missing: { label: "缺失", tone: "warn" },
    reused: { label: "沿用已有配置", tone: "success" },
    defaulted: { label: "使用默认值", tone: "info" },
    invalid: { label: "校验不通过", tone: "danger" },
    confirmation_required: { label: "需确认授权", tone: "warn" },
    unmounted: { label: "不挂载", tone: "neutral" },
  },
};

export function statusInfo(value: string, domain: StatusDomain = "common"): StatusInfo {
  return DOMAIN_STATUS_META[domain]?.[value] ?? STATUS_META[value] ?? { label: value, tone: "neutral" };
}

export const AGGREGATE_LABELS: Record<string, string> = {
  task: "任务",
  agent_run: "Agent 运行",
  integration: "合并队列",
  github_actions: "GitHub Actions",
  repository: "代码仓库",
  source_revision: "源码版本",
  build: "镜像构建",
  source_acceptance: "源码验收",
  release_validation: "发布验证",
  release: "发布版本",
  delivery: "交付对象",
  delivery_config: "环境运行配置",
  deployment: "部署执行",
  deployment_analysis: "部署分析",
  maintenance: "目标机维护",
  incident: "项目故障",
  incident_investigation: "故障调查",
  incident_repair: "故障修复",
  incident_restart: "服务重启",
  environment_restart: "环境服务重启",
  environment_backup: "环境备份",
  environment_restore: "环境还原",
  emergency_priority: "紧急排序",
  emergency_budget: "应急预算",
  project: "项目",
  workspace: "工作区",
  workspace_development_environment: "托管开发环境",
  human_test: "人工测试",
  preview: "预览环境",
};

export function canJumpEvent(
  ev: { aggregate_kind: string; aggregate_id: string },
): boolean {
  return (
    ev.aggregate_kind === "task"
    || ev.aggregate_kind === "integration"
    || ev.aggregate_kind === "delivery"
    || ev.aggregate_kind === "release"
    || ev.aggregate_kind === "deployment_plan"
    || ev.aggregate_kind === "deployment"
    || ev.aggregate_kind === "delivery_config"
    || ev.aggregate_kind === "maintenance"
    || ev.aggregate_kind === "github_actions"
    || ev.aggregate_kind === "incident"
    || ev.aggregate_kind === "incident_repair"
  );
}

export const ROLE_LABELS: Record<string, string> = {
  coordinator: "协调者",
  developer: "开发",
  verifier: "验证者",
  reviewer: "审查者",
  operator: "运维操作者",
  deployment_planner: "部署分析",
  tester: "测试者",
  deployment_approver: "部署批准人",
};

export const RUN_OUTCOME_LABELS: Record<string, string> = {
  tool_requests: "等待工具调用",
  waiting_condition: "等待外部长操作",
  submitted: "已提交工作项结果",
  continue_required: "已达本轮上限 · 待继续",
};

export const STEP_KIND_LABELS: Record<string, string> = {
  artifact_prepare: "制品准备与加载",
  runtime_input_check: "运行输入与环境核对",
  database_migrate: "数据库迁移",
  service_update: "服务更新与切换",
  health_verify: "健康持续观察",
  approved_compensation: "按计划恢复服务",
};

export const STOP_MODE_LABELS: Record<string, string> = {
  cancel_transfer_then_reconcile: "停止制品准备并核对原操作状态",
  stop_read_only: "只读检查停止",
  database_transaction_boundary: "等待数据库事务结束",
  reconcile_service_transition: "结束服务切换并核对实例",
};

export const FAILURE_POLICY_LABELS: Record<string, string> = {
  stop_and_reconcile: "停止并核对（不自动回滚）",
  approved_compensation: "按已批准补偿步骤处理",
  wait_and_reconcile: "失联等待并核对原步骤",
};

export const ACTION_META: Record<string, { label: string; group: string }> = {
  "resource.read": { label: "读取项目与资源信息", group: "只读查询" },
  "operation.query": { label: "查询操作与执行状态", group: "只读查询" },
  "task.command": { label: "创建、启动与推进任务", group: "任务控制" },
  "task.cancel": { label: "请求取消与取消核对", group: "任务控制" },
  "operation.request": { label: "发起构建与工程操作", group: "工程执行" },
  "operation.stop": { label: "请求停止运行中操作", group: "工程执行" },
  "operation.reconcile": { label: "核对未知结果操作", group: "工程执行" },
  "workspace.write": { label: "项目工作区写入权限", group: "工程执行" },
  "candidate.submit": { label: "生成并提交候选版本", group: "工程执行" },
  "review.submit": { label: "提交审查与合入批准", group: "审查与人测" },
  "human_test.enter": { label: "进入人工测试与隔离预览", group: "审查与人测" },
  "human_test.pass": { label: "提交人工测试通过", group: "审查与人测" },
  "human_test.request_changes": { label: "提交人工测试需修改", group: "审查与人测" },
  "human_test.skip": { label: "按策略跳过人工测试", group: "审查与人测" },
  "deployment.approve": { label: "批准部署计划", group: "发布交付" },
  "actions.dispatch": { label: "触发 GitHub Actions 工作流", group: "工程执行" },
  "incident.respond": { label: "认领和关闭故障、确认通知、参与模型调查", group: "发布交付" },
  "incident.request": { label: "创建故障修复任务和申请应急预算", group: "发布交付" },
  "incident.approve": { label: "批准紧急排序和应急预算", group: "发布交付" },
  "maintenance.request": { label: "申请环境维护", group: "发布交付" },
  "maintenance.approve": { label: "审批环境维护", group: "发布交付" },
  "project.manage": { label: "管理项目设置、角色和部署分析", group: "项目管理" },
  "fact.archive": { label: "归档延迟到达的记录", group: "项目管理" },
};

export interface CodeExplanation {
  title: string;
  hint?: string;
}

const CODE_EXPLANATIONS: Record<string, CodeExplanation> = {
  operation_not_found: { title: "当前项目中找不到这条操作", hint: "请核对所选项目和操作 ID。" },
  operation_record_missing: { title: "找不到操作对应的执行记录", hint: "请保留操作 ID，联系管理员核对原记录。" },
  operation_identity_conflict: { title: "该操作 ID 已用于另一条请求", hint: "请先查询原操作，确认提交的内容。" },
  actions_not_configured: { title: "该项目尚未配置 GitHub Actions", hint: "请管理员在 Hub 中登记获批的仓库、工作流和提交。" },
  actions_invalid_configuration: { title: "GitHub Actions 配置有误", hint: "请管理员核对 Hub 中的仓库、工作流 ID 和完整提交 SHA。" },
  actions_source_mismatch: { title: "缺少依据，无法核实批准的提交", hint: "请核对项目导入的源码和 Hub 配置的提交 SHA。" },
  actions_target_changed: { title: "GitHub Actions 目标已更改", hint: "请刷新概览。查询原操作时需恢复原仓库、工作流和提交配置。" },
  actions_dispatch_active: { title: "该工作流还有未结束或待核对的触发", hint: "请在 GitHub Actions 中选择原操作，刷新并核对运行结果。" },
  actions_operation_not_found: { title: "当前项目没有这条 GitHub Actions 操作", hint: "请核对项目和操作编号。" },
  actions_api_base_url_invalid: { title: "GitHub Actions API 地址无效", hint: "请填写有效的 https:// 地址（本机调试允许 http://127.0.0.1 或 http://localhost），不含凭据、查询参数和片段。" },
  actions_ref_invalid: { title: "GitHub Actions 目标分支或标签名称无效", hint: "不能包含空白、换行、反斜杠或 ..。" },
  actions_input_invalid: { title: "GitHub Actions 输入参数无效", hint: "键名不超过 64 字符、值不超过 512 字符，且不能包含空字节。" },
  ref_unavailable: { title: "无法读取目标分支或标签", hint: "请核对引用名称和 Hub 的仓库读取权限。" },
  ref_mismatch: { title: "目标分支或标签未指向批准的提交", hint: "请确认该引用对应的提交 SHA 与项目批准的提交一致。" },
  workspace_not_materialized: { title: "工作区还没有准备好代码", hint: "请查看工作区准备进度，准备完成后再读取文件。" },
  workspace_operation_pending: { title: "工作区操作还在执行", hint: "请等待原操作返回结果。" },
  workspace_already_materialized: { title: "代码已经准备好，可以读取文件。" },
  agent_workspace_environment_not_ready: { title: "开发环境尚未就绪", hint: "请查看环境启动进度和最近的错误。" },
  agent_workspace_preparing: { title: "正在准备工作区代码，就绪后会自动开始开发。" },
  verification_passed: { title: "正式验收通过" },
  verification_failed: { title: "正式验收未通过", hint: "请打开报告查看未通过的检查项。" },
  verification_unusable: { title: "当前验收报告不可用", hint: "请核对报告对应的候选版本、输入与运行环境。" },
  tool_result_recorded: { title: "工具执行结果已记录" },
  web_domain_invalid: { title: "允许域名格式无效", hint: "请填写标准公开域名，例如 docs.python.org，不能填 IP、localhost 或完整网址。" },
  web_access_disabled: { title: "该项目未开启 Agent 联网权限" },
  web_search_provider_unavailable: { title: "本机搜索服务不可用", hint: "请确认 Hub 已启用并启动本机 SearXNG 服务。" },
  web_tool_quota_exceeded: { title: "本轮联网调用次数已达上限" },
  direct_https_hub_url_unreachable: { title: "远端无法直连 Hub", hint: "请填写从目标机可访问且与证书匹配的 HTTPS 地址。" },
  ssh_install_checks_failed: { title: "安装环境检查未通过", hint: "请逐项修复后重新检查。" },
  ssh_authentication_or_probe_failed: { title: "登录或环境检查失败", hint: "请核对 SSH 登录信息和目标机 Bash 环境。" },
  hub_ca_certificate_required: { title: "缺少当前实例的 CA 证书", hint: "请提供该证书或配置 CLOUDHELM_REMOTE_CA_FILE。" },
  secret_reference_invalid: { title: "密钥引用格式有误", hint: "请从 Hub 已登记的版本化密钥引用中选择，不要直接输入密码或连接串。" },
  validation_operation_pending: { title: "原验证仍在执行或等待核对", hint: "请刷新并查看原操作，确认结果前不能再次提交。" },
  final_build_unconfirmed: { title: "尚未取得最终构建结果", hint: "请打开原构建操作核对状态。" },
  final_build_failed: { title: "最终构建失败", hint: "请打开构建操作查看原因，修复后再验收。" },
  build_project_delivery_required: { title: "项目描述缺少服务或入口声明", hint: "请在 cloudhelm.project.json 中补充 services、entry_service 及必要的预览或验收配置。" },
  project_acceptance_commands_required: { title: "命令验收模式至少需要配置一条命令", hint: "请在 cloudhelm.project.json 的 acceptance.commands 中添加验收命令。" },
  project_acceptance_http_checks_required: { title: "HTTP 验收模式至少需要配置一项检查", hint: "请在 cloudhelm.project.json 的 acceptance.http_checks 中添加接口检查。" },
  project_acceptance_json_path_required: { title: "配置 json_equals 时必须同时提供 json_path", hint: "请在对应的 HTTP 检查项补充 json_path 字段。" },
  project_acceptance_check_id_duplicate: { title: "验收检查项 ID 重复", hint: "请确保 acceptance.commands 与 acceptance.http_checks 中所有检查 ID 唯一。" },
  project_acceptance_command_id_duplicate: { title: "验收命令 ID 重复", hint: "请为每条验收命令设置唯一的 id。" },
  project_acceptance_path_invalid: { title: "HTTP 验收路径必须以 / 开头" },
  project_acceptance_status_invalid: { title: "HTTP 验收预期状态码必须在 100 至 599 之间" },
  project_preview_entry_duplicate: { title: "预览入口名称重复", hint: "请为 preview.entries 中的每个入口设置唯一的 name。" },
  project_preview_docs_path_api_only: { title: "仅 api_http 入口可配置 docs_path" },
  preview_origin_invalid: { title: "预览入口地址格式无效", hint: "请使用合法的 HTTPS 地址，或本机回环 HTTP 地址（不含路径、参数与凭据）。" },
  preview_https_origin_required: { title: "非本机预览入口必须使用 HTTPS" },
  preview_dns_name_required: { title: "HTTPS 预览入口必须使用有效域名，不能直接填 IP" },
  rework_resolution_evidence_required: { title: "关闭返工须提供新的验证报告 ID 或构建操作 ID" },
  merge_review_evidence_required: { title: "提交审查须绑定验证报告 ID 或构建操作 ID" },
  work_item_acceptance_evidence_required: { title: "接受工作项须绑定验证报告 ID 或构建操作 ID" },
  work_item_acceptance_build_not_selected: { title: "尚未绑定本次合入的构建操作", hint: "请核对当前任务合并队列中已合入的构建记录。" },
  delivery_secret_key_unconfigured: { title: "Hub 未配置部署密钥加密主密钥", hint: "请在 Hub 服务环境设置 CLOUDHELM_DELIVERY_SECRET_KEY_FILE。" },
  delivery_secret_key_invalid: { title: "Hub 部署密钥主密钥文件权限或格式无效" },
  delivery_secret_decryption_failed: { title: "部署密钥解密或校验失败" },
  deployment_secret_kind_mismatch: { title: "所选密钥类型与槽位要求不匹配（环境变量 / 机密文件）" },
  deployment_config_file_unavailable: { title: "所选环境配置文件不存在或摘要不一致" },
  environment_secret_too_large: { title: "密钥大小超过 256 KiB 上限或为空" },
  environment_secret_name_invalid: { title: "密钥名称格式不符合要求" },
  environment_secret_value_invalid: {
    title: "环境变量密钥不能为空且不能包含空字节",
    hint: "支持多行文本（如 PEM 证书或私钥），但不能为空值且不能含空字节。",
  },
  remote_registry_access_denied: {
    title: "目标节点拉取容器镜像被拒绝",
    hint: "请核对镜像仓库地址、镜像路径和所选 Registry 凭据的拉取权限。",
  },
  remote_database_secret_rotation_failed: {
    title: "数据库凭据轮换失败",
    hint: "请核对数据库运行状态和新的凭据版本，确认原操作结果后再试。",
  },
  remote_migration_command_failed: {
    title: "数据库迁移命令执行失败",
    hint: "请查看迁移命令输出与目标数据库状态，修复后再重新发起部署。",
  },
  deployment_target_capacity_exceeded: {
    title: "目标节点剩余资源不足，无法容纳当前环境配额",
    hint: "请检查同机的构建和各环境用量，调整配额或等待资源释放。",
  },
  deployment_registry_source_invalid: {
    title: "Registry 镜像源配置无效",
    hint: "请检查服务名、Registry 地址、仓库路径、Manifest/Config 摘要、目标架构与凭据绑定。",
  },
  registry_credential_not_found: {
    title: "找不到所选的 Registry 凭据",
    hint: "请刷新项目 Registry 凭据列表后重新选择。",
  },
  registry_credential_secret_invalid: {
    title: "Registry 凭据密钥无效",
    hint: "密钥不能为空，且不能包含换行符或空字节。",
  },
  registry_credential_secret_too_large: {
    title: "Registry 凭据密钥超过 16 KiB 上限",
  },
  registry_credential_username_required: {
    title: "Basic 认证方式必须填写用户名",
  },
  registry_credential_username_unsupported: {
    title: "Bearer 令牌方式不需要填写用户名",
  },
  deployed_app_no_http_endpoint: {
    title: "当前部署没有暴露 HTTP 入口",
  },
  deployed_app_endpoint_not_found: {
    title: "找不到所选的应用入口服务或端口",
    hint: "请刷新部署计划后重新选择入口。",
  },
  deployed_app_upstream_unreachable: {
    title: "无法连接到远端应用端口",
    hint: "请检查目标服务是否正常运行并监听对应端口。",
  },
  deployed_app_request_too_large: {
    title: "应用请求体超过 32 MiB 上限",
  },
  deployed_app_response_too_large: {
    title: "应用响应内容超过大小上限，已拦截",
  },
  environment_secret_base64_invalid: { title: "机密文件编码无效" },
  environment_config_file_too_large: { title: "配置文件超过 64 KiB 上限" },
  environment_config_file_content_unsafe: { title: "配置文件不能包含私钥或空字节，机密文件请改用密钥上传" },
  remote_bundle_permit_invalid: { title: "拉取部署密钥的步级许可无效或已过期" },
  deployment_result_not_found: { title: "此项目或所选环境下找不到该记录，请核对编号" },
  probe_service_not_deployed: { title: "探测方式与当前部署不符，请刷新环境后重选" },
  release_service_order_unsupported: { title: "依赖顺序不受支持", hint: "请核对服务间的 depends_on 关系，确保启动顺序合理且无循环。" },
  validation_interrupted: { title: "验证中断，尚未找到完整结果", hint: "请按原操作核对执行器与资源，避免重复启动。" },
  verification_round_interrupted: { title: "验收中断，已确认没有在用的验收资源", hint: "请重新发起构建并验收。" },
  verification_resource_stop_unconfirmed: { title: "验收资源回收尚未确认", hint: "请核对原资源服务的停止结果。" },
  hub_url_invalid: {
    title: "Hub 地址格式无效",
    hint: "请输入完整地址，例如 https://hub.example.com 或 http://127.0.0.1:19080（不含路径和参数）。",
  },
  hub_https_or_explicit_loopback_required: {
    title: "仅允许 HTTPS 或已勾选的本机 HTTP 地址",
    hint: "如果连接本机 HTTP 服务（127.0.0.1 / [::1]），请先勾选「允许本机 HTTP 连接」。",
  },
  hub_unreachable: {
    title: "无法连接到 Hub 服务",
    hint: "请确认 Hub API 已启动、端口正确且本机网络可达。",
  },
  authentication_failed: {
    title: "会话凭据认证失败或已过期",
    hint: "请重新导入有效的会话凭据文件，或联系项目管理员重新签发。",
  },
  credential_not_available: {
    title: "本机凭据存储中未找到该 Hub 的凭据",
    hint: "首次连接请勾选「从本机文件导入会话凭据」。",
  },
  credential_import_cancelled: {
    title: "已取消凭据文件选择",
  },
  credential_file_invalid: {
    title: "凭据文件格式不符合要求",
    hint: "请选择纯文本会话令牌文件（32～100 字节可见 ASCII）。",
  },
  api_schema_not_supported: {
    title: "Hub API 协议版本不兼容",
    hint: "当前桌面端与 Hub 服务端版本不兼容，请升级到同一版本。",
  },
  access_revoked: {
    title: "当前会话授权已被撤销或变更",
    hint: "旧同步范围和预览窗口已清理，请重新连接以获取最新权限。",
  },
  snapshot_scope_too_large: {
    title: "项目快照超出单次体积或对象上限",
    hint: "项目对象过多，请按具体对象 ID 查询。",
  },
  request_unconfirmed: {
    title: "请求发送后未收到明确响应",
    hint: "请勿直接重复提交，在顶部黄色提示条按原请求核对结果即可。",
  },
  command_unconfirmed: {
    title: "操作结果尚未确认",
    hint: "请按原请求核对或重试，以服务端最终状态为准。",
  },
  json_object_required: {
    title: "TaskDeclaration 必须是 JSON 对象（以 { 开头）",
  },
  work_plan_already_started: { title: "已有分工、会话或工作区，请刷新后查看当前工作项" },
  work_plan_not_started: { title: "原开发者尚未建立工作区，请先启动开发或直接确认初始分工" },
  work_plan_expanded: { title: "已保存新分工，原开发者继续使用已有工作区" },
  work_plan_consolidated: { title: "已将开发工作交给指定工作项，原工作区和改动已保留" },
  work_plan_path_already_changed: { title: "原开发者已写过部分文件，请把这些文件留给原开发者" },
  work_plan_consolidation_invalid: { title: "至少要有两个开发项，请从当前开发项中选择一方继续" },
  task_requirement_changed: { title: "新需求和检查方式已生效，工作区和已有代码已保留" },
  requirement_plan_required: { title: "请核对当前的单人工作项或多人分工后再变更需求" },
  project_name_required: { title: "项目名称不能为空" },
  project_renamed: { title: "项目名称已更新" },
  preview_environment_revision_conflict: {
    title: "预览环境版本已变化",
    hint: "请先刷新预览环境状态，再重新操作。",
  },
  preview_development_operation_invalid: {
    title: "无效的开发环境准备操作",
    hint: "请填写当前任务下开启了预览支持的托管开发环境准备操作 ID。",
  },
  preview_development_already_registered: {
    title: "该开发环境已登记预览实例",
    hint: "请直接使用已生成的预览环境 ID 刷新或打开。",
  },
  preview_environment_binding_forbidden: {
    title: "预览不能使用部署环境",
    hint: "请移除请求中的 binding_id 或项目描述中的 preview.env_binding_id，改用测试参数和专用测试凭据。",
  },
  preview_proxy_revocation_pending: { title: "正在等待预览代理确认所有连接已断开" },
  preview_parameters_contain_secret: { title: "普通测试参数不能包含密钥或密钥引用" },
  preview_parameter_undeclared: { title: "请只填写当前候选声明的普通参数" },
  preview_parameter_required: { title: "缺少必填测试参数，请补全预览参数后再启动" },
  preview_parameter_invalid: { title: "请核对测试参数的类型和取值范围" },
  preview_test_secret_required: { title: "缺少专用测试凭据，请联系管理员配置当前候选的测试文件" },
  preview_config_file_unavailable: { title: "缺少必填的测试配置文件" },
  preview_test_inputs_invalid: { title: "请联系管理员核对预览测试文件清单" },
  preview_test_file_unavailable: { title: "预览测试文件不存在或无法读取" },
  preview_test_file_invalid: { title: "请联系管理员核对预览测试文件的内容和大小" },
  preview_test_inputs_changed: { title: "测试文件已变化，请停止本次预览后重新启动" },
  preview_profile_not_supported: {
    title: "当前候选没有可用的预览配置",
    hint: "请核对项目的预览与运行配置后再试。",
  },
  preview_not_applicable: {
    title: "该项目不提供在线预览",
    hint: "请在人工测试中通过验证报告和构建产物完成核验。",
  },
  preview_service_missing: {
    title: "预览入口服务未出现在 Compose 服务列表中",
    hint: "请核对 cloudhelm.project.json 中的 preview.entry_service。",
  },
  formal_preview_not_registered: {
    title: "当前 Hub 未启用独立预览",
    hint: "请连接已配置独立预览路线与 HTTPS 入口的 Hub。",
  },
  formal_preview_runner_not_registered: {
    title: "未找到可用的预览 Runner",
    hint: "请联系管理员检查预览 Runner 与存储登记。",
  },
  formal_preview_runner_limits_unsupported: {
    title: "预览资源槽位不足",
    hint: "请先停止其他占用的预览环境，或核对共享资源池配额。",
  },
  preview_clock_unavailable: {
    title: "服务端预览时钟不可用",
    hint: "已暂停开放预览，请检查服务端运行环境。",
  },
  requirement_scope_incomplete: { title: "请按最新分工逐项确认所有开发工作，排除集成项和已移交的工作" },
  requirement_change_invalid: { title: "请至少选择一项需要修改或复查的工作" },
  requirement_current_writes: {
    title: "任务还有写入未核对，需求暂未变更",
    hint: "请到「操作状态查询」按原操作编号确认写入已结束，再提交变更。",
  },
  requirement_assignment_changed: { title: "只有目标不变、依赖项也不受影响的工作，才能选「不受影响」" },
  work_plan_transfer_invalid: { title: "只能在两个不同的开发工作项之间转交文件" },
  work_plan_last_path: { title: "转出方至少需要保留一个可写文件" },
  workspace_work_item_closed: { title: "该工作项已结束，不能再写入或转交文件" },
  workspace_write_ownership_conflict: { title: "工作区正在交接或已由其他用户接手", hint: "请刷新工作区，核对当前接管人和交接状态。" },
  workspace_handoff_owner_required: { title: "请由原接管人确认交还的修改" },
  workspace_handoff_input_not_current: { title: "交还后任务输入已变化，请重新核对当前需求" },
  workspace_write_generation_conflict: { title: "工作区写入权限已变化，请重新读取文件" },
  workspace_revision_conflict: { title: "工作区版本已变化，请刷新后再操作" },
  workspace_reader_unavailable: { title: "暂时无法读取工作区，请检查执行器存储" },
  workspace_code_secret_path: { title: "不能在接手页面打开敏感文件" },
  workspace_edit_secret_content: { title: "文件含敏感信息，无法在线编辑" },
  workspace_code_not_text: { title: "此处只支持 UTF-8 文本文件" },
  workspace_code_file_too_large: { title: "此处只能编辑不超过 48 KiB 的文件" },
  agent_work_item_has_active_run: { title: "相关工作项仍在运行或排队，请等本轮结束" },
  agent_operation_waiting: { title: "相关会话还在等待操作结果，请先核对原操作" },
  agent_wait_cycle: { title: "开发会话正在互相等待，请先确定由谁回复，再继续对应会话" },
  agent_reply_waiting: { title: "等待其他开发会话回复" },
  agent_proposal_waiting: { title: "等待接口变更提案处理结果" },
  agent_proposal_decided: { title: "协调 Agent 已完成接口变更提案复核" },
  interface_proposal_escalated: {
    title: "接口变更提案需要人工决定",
    hint: "请查看提案内容并决定批准或驳回。",
  },
  proposal_resolved: { title: "接口变更提案已处理" },
  interface_proposal_approved: { title: "已批准接口变更提案" },
  interface_proposal_rejected: { title: "已驳回接口变更提案" },
  rework_needs_decision: { title: "同一问题多次返工，代码和测试结果没有变化，请在开发会话补充处理意见" },
  model_pricing_unavailable: { title: "无法预留费用，请在模型配置中补全模型和所选档位的单价" },
  work_item_integration_pending: { title: "开发候选已齐，等待组合代码和准备联调环境" },
  composition_queued: { title: "组合请求已排队，请在「组合候选与联调」查看进度" },
  composition_ready: { title: "集成候选已保存，可查看各开发项的来源版本" },
  composition_inputs_changed: { title: "组合所用的版本已过期，请刷新后重新选择候选" },
  composition_pending: { title: "已有组合请求在处理，请刷新查看结果" },
  composition_sources_missing: { title: "缺少开发候选，请核对分工并等相关负责人提交" },
  composition_workspace_mismatch: { title: "集成工作区与本次分工不符，请核对工作区和起始提交" },
  composition_binding_mismatch: { title: "组合操作与原请求不符，请按操作编号核对执行记录" },
  developer_candidate_not_current: { title: "开发候选已过期，请相关负责人重新提交候选后再组合" },
  candidate_file_conflict: {
    title: "多方对同一文件做了不同修改",
    hint: "请核对各方改动，指定一人处理冲突。相关开发项重新提交后，再选择候选组合。",
  },
  candidate_path_not_allowed: { title: "候选中有超出可写范围的改动，请核对文件分工后重新提交" },
  candidate_base_mismatch: { title: "候选的起始提交不一致，请从同一个提交重新准备候选" },
  work_plan_path_conflict: { title: "同一文件只能交给一人，请检查重复的路径" },
  work_plan_path_not_allowed: { title: "有文件不在当前项目的可构建范围内" },
  work_plan_dependency_cycle: { title: "工作项正在互相等待，请调整依赖关系" },
  work_plan_dependency_unknown: { title: "依赖的工作项不在本次分工里" },
  work_plan_key_duplicate: { title: "工作项名称重复" },
  work_plan_key_reserved: { title: "integration 已留给平台集成" },
  work_plan_budget_exceeded: { title: "分给各项的预算合计超过任务预算" },
  work_plan_too_large: { title: "单项分工超过 32 KiB，请精简说明或文件列表" },
  work_item_dependencies_pending: { title: "正在等待其他工作项提交候选版本" },
  agent_work_item_not_development: { title: "集成项由平台组合代码，不能启动开发会话" },
  workspace_path_not_assigned: {
    title: "该文件未分配给当前工作项，未写入任何改动",
    hint: "请在「Agent 推进」查看可写文件，需要时先转交文件。",
  },
  model_budget_exhausted: {
    title: "可用预算不足",
    hint: "请核对预算上限、已用费用和待核对请求。修复任务可在故障详情的「关联与预算」申请应急预算。",
  },
  model_request_reconciliation_required: { title: "还有模型请求的费用待核对，暂时无法继续", hint: "请查看模型请求明细，待费用核对后再试。" },
  evidence_window_in_future: { title: "查询截止时间晚于 Hub 当前时间，请改选过去的时段" },
  investigation_release_missing: { title: "故障发生时没有关联上线版本，请通过日志与指标人工排查" },
  investigation_release_changed: { title: "线上版本已变更，无法继续调查原版本，请刷新并核对故障记录" },
  investigation_budget_mismatch: { title: "该故障已有调查总预算，请刷新后沿用原预算" },
  incident_not_active: { title: "故障已恢复或已关闭，无法继续调查" },
  restart_incident_changed: { title: "故障状态已变化，请刷新后核对重启申请" },
  restart_environment_busy: { title: "环境暂不可重启，请核对正在处理的操作、维护状态和上线版本" },
  restart_state_changed: { title: "目标机状态与部署记录不符，请核对各服务、镜像和数据库版本" },
  restart_plan_expired_or_changed: { title: "重启计划已过期或现场发生变化，请重新核对" },
  restart_approval_mismatch: { title: "申请已处理或计划摘要不匹配，请按原操作编号核对" },
  restart_not_found: { title: "找不到这次重启记录，请刷新故障详情" },
  target_observation_missing: { title: "尚未收到目标机上报，请检查节点连接" },
  target_build_binding_missing: { title: "项目还没有匹配的构建节点", hint: "请为目标安装和平台登记 Runner。" },
  target_build_binding_ambiguous: { title: "项目匹配到多个构建节点，请指定目标安装和平台" },
  target_build_host_mismatch: { title: "构建节点和部署目标不在同一台物理机上" },
  target_build_archive_store_missing: { title: "这个构建节点还没有绑定归档库" },
  target_build_archive_store_mismatch: { title: "归档库与构建节点或部署目标不匹配" },
  resource_pool_not_registered: { title: "尚未登记这台物理机的资源池" },
  shared_host_capacity_exceeded: { title: "整机可分配资源不足，请检查同机的构建和线上服务" },
  resource_environment_or_unknown_occupancy_unverified: { title: "整机占用尚未核清，请检查节点上的进程、容器和挂载" },
  target_build_destination_invalid: { title: "目标机构建需要把镜像保存在本机，请检查 Runner 配置" },
  target_build_node_archive_required: { title: "该版本只有 Hub 镜像，请在目标机重新构建后再部署" },
  target_build_runner_mismatch: { title: "这个版本在另一台 Runner 上构建，请选择当前目标机构建的版本" },
  target_build_runner_unavailable: { title: "请核对 Runner 登记及构建平台" },
  remote_kernel_limit_exceeds_reservation: { title: "节点的 cgroup 上限超过计划配额，请核对安装时设置的 CPU、内存和进程数" },
  remote_disk_hard_limit_exceeds_reservation: { title: "节点的专用挂载盘大于计划磁盘配额，请核对安装配置" },
  target_observation_stale: { title: "目标机上报已过期，请等待节点重新上报再核对" },
  target_state_unknown: { title: "目标机尚未核清当前状态，请查看环境和节点记录" },
  repair_environment_busy: { title: "目标机仍在维护或有未完成的操作，请等待核对结果" },
  repair_environment_drift: { title: "发现未登记的资源，请先核对目标环境" },
  repair_observation_changed: { title: "现场已变化或观测超过 60 秒，请重新核对线上版本后提交" },
  repair_release_mismatch: { title: "服务状态或版本不符，请核对各服务容器和最近一次部署" },
  repair_database_mismatch: { title: "线上数据库修订与发布版本不符，请核对迁移结果" },
  repair_image_mismatch: { title: "实际镜像与发布制品不符，请核对对应服务" },
  repair_configuration_mismatch: { title: "线上服务配置与原部署记录不符" },
  repair_operation_mismatch: { title: "服务来源与原部署不符，请核对部署计划和操作编号" },
  repair_repository_mismatch: { title: "来源构建或仓库与发布记录不符，请核对发布版本" },
  managed_source_read_only: { title: "仓库为只读，无法创建维护分支" },
  repair_commit_unavailable: { title: "无法读取线上版本的源码提交，或文件与构建记录不符" },
  repair_storage_unavailable: { title: "无法读取托管仓库，请检查开发存储" },
  repair_branch_conflict: { title: "维护分支已有其他提交，请先核对分支内容" },
  repair_already_created: { title: "此故障已有修复任务，请刷新后查看原任务和验收要求" },
  repair_criteria_contains_credentials: { title: "请从验收要求中移除凭据" },
  repair_incident_inactive: { title: "故障已恢复或关闭，无法新建修复任务" },
  incident_repair_mismatch: { title: "任务与该故障不匹配，请刷新后核对修复任务" },
  incident_repair_not_active: { title: "故障或修复任务已结束，不能再变更优先级和预算" },
  emergency_budget_not_pending: { title: "这笔预算已过期或已审批，请刷新后查看" },
  emergency_budget_expired: { title: "应急预算已过期，请选择将来的截止时间" },
  model_reservation_bound_insufficient: {
    title: "历史预留上限校验未通过",
    hint: "请检查模型定价和任务预算设置。",
  },
  model_reservation_bound_exceeded: {
    title: "历史请求超出原预留上限",
    hint: "请在 Run 明细里核对对应请求记录。",
  },
  task_paused: { title: "任务已暂停", hint: "恢复任务后会继续处理已收到的结果。" },
  workspace_handoff_active: { title: "工作区正在由用户接管", hint: "交还工作区并确认改动后可继续。" },
  permission_denied: { title: "发起人缺少执行权限" },
  permission_revision_changed: { title: "发起人的权限已变更" },
  identity_not_current: { title: "发起人的账号已失效" },
  agent_budget_currency_unsupported: {
    title: "模型计价币种与预算币种不匹配",
    hint: "请选择同币种的模型或免费模型。",
  },
  agent_model_configuration_not_configured: {
    title: "尚未配置任何已启用的模型配置",
    hint: "请先前往「模型配置」创建并启用全局或项目级模型配置。",
  },
  agent_model_configuration_not_found: {
    title: "未找到指定的模型配置",
    hint: "请刷新模型配置目录，确认目标配置 ID 仍存在。",
  },
  agent_model_configuration_disabled: {
    title: "所选模型配置已停用",
    hint: "请先在「模型配置」中重新启用该配置，或改选其他已启用配置。",
  },
  agent_model_configuration_unsupported: {
    title: "模型配置或模型名称不受当前作用域支持",
    hint: "请确认所选模型属于当前项目或全局已启用配置，且模型名存在于该配置列表中。",
  },
  agent_model_output_limit_exceeded: {
    title: "单轮输出 Token 上限超过所选模型配置上限",
    hint: "请调小单轮输出上限，或在「模型配置」中调高该模型的最大输出 Token。",
  },
  agent_run_cancelled: {
    title: "本轮运行已取消",
    hint: "任务仍处于进行中，可随时继续或新建会话。",
  },
  agent_run_cancel_requested: {
    title: "正在停止本轮运行",
    hint: "后台正在中断当前请求并保存已完成记录，稍后将自动释放占用。",
  },
  agent_run_already_finished: {
    title: "本轮运行已结束，无需取消",
  },
  agent_input_not_current: { title: "本轮运行的输入已变更，请刷新后核对" },
  agent_result_requires_review: { title: "本轮运行已中断，请核对当前权限和输入" },
  agent_session_policy_change_requires_new_session: {
    title: "修改输出 Token 上限需要新建 Session",
    hint: "同一 Agent Session 内保持初始运行策略不变；如需调整请启动新 Session。",
  },
  task_deleted: {
    title: "任务已删除",
  },
  task_has_active_agent_runs: {
    title: "任务下还有排队或运行中的 Agent Run，暂不能删除",
    hint: "请先等它们结束，或在「Agent 推进」里取消对应 Run 后再删。",
  },
  task_has_active_dev_environments: {
    title: "任务下还有未销毁的开发环境，暂不能删除",
    hint: "请先在工作区抽屉里销毁开发环境。",
  },
  task_has_active_previews: {
    title: "任务下还有运行中的预览环境，暂不能删除",
    hint: "请先停止对应的应用预览。",
  },
  task_has_active_human_tests: {
    title: "任务下还有进行中的人工测试，暂不能删除",
    hint: "请先结束或取消当前人工测试轮次。",
  },
  task_has_active_merge_queue: {
    title: "任务在合并队列里还有未结束的条目，暂不能删除",
    hint: "请先等待合入完成或从合并队列撤回。",
  },
  task_has_unreleased_resources: {
    title: "任务还有未结束或结果不明的操作，或有资源未确认释放，暂不能删除",
    hint: "请先到「操作状态查询」核对相关操作结果。",
  },
  task_referenced_by_release: {
    title: "已有 Release 关联到该任务，不能删除",
    hint: "已被 Release 引用的任务会保留以便发布追溯。",
  },
  agent_session_deleted: {
    title: "Session 已删除",
  },
  agent_session_not_found: {
    title: "未找到该 Session（可能已被删除）",
  },
  agent_session_version_conflict: {
    title: "Session 版本已变化，请刷新后再操作",
  },
  agent_session_has_active_run: {
    title: "已有一轮执行在排队或运行中",
    hint: "请等本轮结束后再操作。",
  },
  agent_session_has_pending_wait: {
    title: "该 Session 还有正在等待的后台操作，暂不能删除",
    hint: "请等关联操作返回并处理完后再删除。",
  },
  model_config_deleted: {
    title: "模型配置已删除",
  },
  model_config_in_use: {
    title: "有排队或运行中的 Agent Run 正在使用该模型配置，暂不能删除",
    hint: "请先等这些 Run 结束或取消它们后再删。",
  },
  check_passed: {
    title: "开发自测/静态检查通过",
  },
  model_probe_ok: {
    title: "模型端点连通且认证通过",
  },
  model_probe_inference_ok: {
    title: "模型端点流式推理探测成功",
  },
  model_probe_inference_failed: {
    title: "模型端点流式推理探测失败",
    hint: "上游返回错误状态或 SSE 错误事件，请检查模型 ID、协议、额度、推理强度或服务档位。",
  },
  model_probe_streaming_unsupported: {
    title: "模型端点不支持 SSE 流式推理",
    hint: "当前单 Agent 要求上游端点支持 text/event-stream 流式响应，请核对网关配置或协议类型。",
  },
  model_probe_target_forbidden: {
    title: "模型端点目标地址受 SSRF 安全策略禁止",
    hint: "禁止访问云元数据与链路本地网段；项目级探测默认禁止本机/内网地址（需在服务端手动开启）。",
  },
  model_probe_response_too_large: {
    title: "模型列表响应体超过 1 MiB 安全上限",
    hint: "请检查 Base URL 是否指向合规 OpenAI 兼容端点，或勾选「发送流式推理探测」。",
  },
  model_base_url_forbidden: {
    title: "Base URL 指向受禁止的云元数据或保留地址",
  },
  sandbox_exec_node_flag_not_allowed: {
    title: "沙箱禁止传入内联执行或调试参数（如 node -e / --require / --inspect）",
    hint: "仅允许执行工作区内的白名单 .js/.mjs/.cjs 脚本或查看版本。",
  },
  sandbox_exec_node_script_required: {
    title: "沙箱 node 仅允许运行工作区内的 .js/.mjs/.cjs 脚本文件",
  },
  model_probe_auth_failed: {
    title: "模型端点认证失败",
    hint: "请检查 API Key、认证方式或附加请求头。",
  },
  model_probe_timeout: {
    title: "模型端点探测超时",
    hint: "请检查 Base URL 可达性、代理或防火墙设置。",
  },
  model_probe_connection_failed: {
    title: "无法连接目标模型端点",
    hint: "请核对主机名、端口、协议（http/https）与 TLS 证书。",
  },
  agent_model_secret_unavailable: {
    title: "模型配置绑定的加密 API Key 不可用或已吊销",
    hint: "请在「模型配置」中为该配置重新录入并保存有效的 API Key。",
  },
  model_secret_master_key_not_configured: {
    title: "服务端未配置模型密钥主加密文件",
    hint: "请在 Hub API 与 Worker 运行环境中配置受保护的 CLOUDHELM_MODEL_SECRET_KEY_FILE（0600 权限，至少 32 字节），或选用免密模式。",
  },
  model_secret_master_key_invalid: {
    title: "服务端模型密钥主加密文件无效或权限不合规",
    hint: "请确认 CLOUDHELM_MODEL_SECRET_KEY_FILE 为属主私有（0600）、32～4096 字节的普通文件。",
  },
  model_secret_required: {
    title: "该认证模式需要提供有效的 API Key",
    hint: "请填写 API Key，或将认证方式切换为「免密（本地模型）」。",
  },
  model_secret_invalid_or_mismatch: {
    title: "密钥版本引用无效或不属于当前配置作用域",
    hint: "请重新输入 API Key 并保存。",
  },
  model_config_scope_conflict: {
    title: "该配置 ID 已被另一作用域（全局或其它项目）占用",
    hint: "请更换一个新的配置 ID（例如加项目前缀）。",
  },
  model_config_disabled_cannot_be_default: {
    title: "已停用的配置不能设为默认配置",
    hint: "请先勾选启用，再设为默认。",
  },
  deferred_results_required: {
    title: "历史对话存在未闭合的工具调用结果",
    hint: "需先核对原工具调用的最终执行结果，不能跳过未完成调用直接继续。",
  },
  reference_not_registered: {
    title: "引用的需求、源码或验收资产尚未登记",
    hint: "请先完成对应工程引用登记，再创建或推进 Task。",
  },
  reference_kind_mismatch: {
    title: "引用对象类型与目标槽位不匹配",
  },
  version_conflict: {
    title: "对象版本已变化（并发冲突）",
    hint: "请刷新最新快照后基于当前版本重新操作。",
  },
  control_revision_conflict: {
    title: "控制修订已变更",
    hint: "可能已有取消、工作区接管或核对操作生效，请刷新查看最新状态。",
  },
  input_needs_review: {
    title: "当前输入已失效，待人工复核确认",
    hint: "工作区交还或上游变化后，需先确认当前输入才能继续推进。",
  },
  human_test_required: {
    title: "策略要求先完成人工测试",
    hint: "请进入「人工测试」标签选择候选版本并提交测试结论。",
  },
  verification_required: {
    title: "缺少适用的正式验收报告",
    hint: "请确认最新候选版本已完成正式验证且报告处于有效状态。",
  },
  build_migration_chain_unsupported: {
    title: "无法确认候选版本的数据库迁移顺序",
    hint: "请核对每份脚本的 revision 和 down_revision，确保 Alembic 迁移按顺序连接且没有分支。",
  },
  window_not_trusted: {
    title: "当前窗口不在受信任桌面源内",
    hint: "请通过 Windows 原生 CloudHelm Desktop 打开。",
  },
  route_not_allowed: {
    title: "该接口不在桌面端允许的接口范围内",
  },
  session_changed: {
    title: "连接会话已切换，旧请求已自动取消",
  },
  resource_revision_conflict: {
    title: "对象业务版本已变更（并发冲突）",
    hint: "请刷新最新快照后基于当前修订号重新提交。",
  },
  input_validity_revision_conflict: {
    title: "输入有效性修订已变更",
    hint: "请先刷新任务并核对当前有效输入状态。",
  },
  required_work_items_unaccepted: {
    title: "仍有必需工作项尚未接受",
    hint: "需先在合入与选用正式报告后，逐项执行工作项接受。",
  },
  required_acceptance_unsatisfied: {
    title: "正式验收必需检查尚未全部满足",
    hint: "请在「验证报告」标签确认已选用当前适用的全通过正式报告。",
  },
  writes_unsettled: {
    title: "仍有未结束的写操作，暂无法完成任务",
    hint: "请先到「操作状态查询」确认相关操作已结束。",
  },
  human_test_gate_unresolved: {
    title: "策略要求的人工测试尚未通过",
    hint: "请进入「人工测试」标签完成通过或按策略跳过结论。",
  },
  work_item_not_submitted: {
    title: "该工作项尚未处于已提交状态",
    hint: "仅已提交状态的工作项可以执行结果接受。",
  },
  work_item_acceptance_report_not_selected: {
    title: "尚未选用该正式验收报告",
    hint: "请先在「验证报告」标签执行「选用为当前正式验收报告」，再接受工作项。",
  },
  work_item_acceptance_candidate_mismatch: {
    title: "所选候选版本与该工作项提交的版本不一致",
    hint: "请刷新任务，核对该工作项的候选版本和合入记录后再确认接受。",
  },
  work_item_acceptance_evidence_not_current: {
    title: "验收报告或合入证据已不再适用当前输入",
    hint: "请核对合并队列已合入且输入未失效后再重新验收。",
  },
  rework_unresolved: {
    title: "该工作项仍存在未解决的阻塞返工",
    hint: "需修复返工问题并形成新候选与正式验证后才能接受。",
  },
  merge_entry_not_head: {
    title: "仅当前目标分支队列的队首条目允许执行合入",
    hint: "同一目标分支按先后顺序逐个合入，请等待同分支排在前面的条目完成合入或撤回。",
  },
  merge_target_branch_invalid: {
    title: "指定的目标分支名称无效",
    hint: "请填写合法的 Git 分支名，不含空白、反斜杠或 ..。",
  },
  merge_original_candidate_required: {
    title: "入队必须使用工作区生成的原始候选版本",
    hint: "不能使用合并尝试生成的临时集成候选重新入队。",
  },
  merge_candidate_not_fixed: {
    title: "所选开发候选版本尚未锁定或已失效",
    hint: "请确认原候选已成功生成并属于当前有效输入。",
  },
  merge_inputs_not_current: {
    title: "合并条目对应的 Task 输入已过期",
    hint: "请核对当前 Task 输入修订，必要时撤回后基于新输入重新入队。",
  },
  integration_human_review_required: {
    title: "当前状态不支持提交审查，或需要有权限的用户账号操作",
    hint: "仅在等待验收阶段且具备代码审查权限的用户账号可以提交审查意见。",
  },
  integration_review_required: {
    title: "已有审查意见要求修改，暂不能合入",
    hint: "请先查看审查意见并完成修改后再合入。",
  },
  auto_continue_limit_reached: {
    title: "已达到自动续跑轮次上限",
    hint: "可在任务明细中手动继续，或在「项目自动化设置」里调高续跑上限。",
  },
  auto_rework_limit_reached: {
    title: "自动返工已达到次数上限",
    hint: "请查看最近的验收失败项或冲突文件，决定补充指导或人工接管修改。",
  },
  deployment_configuration_required: {
    title: "新版本有新增必填参数或密钥槽位，无法自动沿用旧配置",
    hint: "请按页面提示补全缺失的配置项后重新生成部署计划。",
  },
  deployment_configuration_invalid: {
    title: "提交的运行参数、密钥引用或配置文件不符合版本要求",
    hint: "请检查参数取值范围、Hub 已登记的密钥引用和配置文件版本后重试。",
  },
  duplicate_deployment_binding_ids: {
    title: "默认部署环境列表中包含重复项",
  },
  deployment_binding_not_found: { title: "未找到所选环境，请刷新后重新选择" },
  environment_authorization_missing: { title: "这个环境没有可以撤销的预授权" },
  environment_authorization_source_invalid: { title: "授权仓库与项目当前仓库不一致，请重新选择" },
  environment_authorization_plan_mismatch: { title: "请选择属于当前环境的部署计划" },
  deployment_approval_expiry_invalid: { title: "授权到期时间无效，请核对当前时间和计划执行期限" },
  deployment_manual_approval_required: { title: "这份部署计划需要人工审批" },
  deployment_policy_changed: { title: "原审批所用的权限或预授权已变更" },
  deployment_approval_expired: { title: "部署审批已过期" },
  source_import_not_found: {
    title: "项目还没有可用的已登记源码",
    hint: "请先在「新建需求」的高级选项或「项目自动化设置」中导入源码仓库。",
  },
  source_commit_not_registered: {
    title: "所选提交尚未在这个项目登记",
    hint: "请刷新源码列表，重新选择已登记的提交。",
  },
  deployment_source_changed: {
    title: "项目当前提交已变化",
    hint: "请刷新源码，选择当前提交重新分析。旧建议仍可查阅。",
  },
  deployment_analysis_already_adopted: { title: "这份分析已采纳，请刷新查看采纳记录" },
  deployment_analysis_not_found: { title: "当前项目中找不到这条部署分析，请刷新记录" },
  deployment_analysis_not_completed: { title: "分析尚未完成，暂不能采纳" },
  deployment_analysis_read_only: { title: "部署分析只读，采纳文件建议后会另建开发工作项" },
  deployment_application_unavailable: { title: "所选目录没有可供分析的文件，请核对目录和提交" },
  deployment_sensitive_content: { title: "分析材料含敏感内容，请移除凭据并改用参数名" },
  deployment_evidence_invalid: { title: "建议引用的文件或行号超出了本次实际读取范围" },
  deployment_evidence_required: { title: "模型没有提供可核对的文件依据" },
  deployment_change_path_denied: { title: "建议包含超出应用范围或受保护的文件" },
  deployment_original_unavailable: { title: "原文件无法安全读取，不能生成差异" },
  project_descriptor_unavailable: { title: "无法核对项目的可写范围，请先检查项目描述" },
  project_writable_path_not_allowed: { title: "可写文件重复、受保护或超出项目允许的范围" },
  project_task_inputs_required: { title: "创建任务需选择源码、可写范围和人工测试要求" },
  project_acceptance_unavailable: { title: "无法读取项目的验收配置，请检查 cloudhelm.project.json" },
  project_acceptance_required: {
    title: "项目要求至少一项自动验收检查",
    hint: "请确认开发起点的 cloudhelm.project.json 已声明命令或 HTTP 检查。",
  },
  project_human_test_required: {
    title: "人工测试要求与项目设置不符",
    hint: "请按项目设置启用人工测试，并核对是否允许跳过。",
  },
  git_target_branch_invalid: { title: "目标分支名无效，请填写分支名或 refs/heads/ 开头的完整引用" },
  task_source_prefix_mismatch: { title: "任务的源码子目录与项目登记的目录不一致" },
  git_target_branch_unavailable: { title: "无法读取目标分支，请核对仓库和分支名" },
  git_target_branch_symbolic: { title: "目标分支是符号引用，请改用实际的分支名" },
  source_registration_fact_invalid: {
    title: "源码登记记录与导入结果不一致",
    hint: "请让管理员核对导入记录和托管仓库中的文件清单。",
  },
  source_commit_unavailable: {
    title: "无法读取指定提交",
    hint: "请检查托管仓库是否可读，以及所选提交和源码子目录是否存在。",
  },
  source_storage_unavailable: {
    title: "源码存储暂时不可用",
    hint: "请检查 Hub 的工程存储登记与挂载状态后重试。",
  },
  merge_entry_not_reconcilable: {
    title: "当前条目不处于可核对的准备或合入中状态",
  },
  release_build_not_verified: {
    title: "源构建尚未成功或缺少有效验证结果",
    hint: "请先在「操作状态查询」确认该构建已成功且结果仍然有效。",
  },
  release_verification_incomplete: {
    title: "发布验证证据未覆盖必需检查或缺少运行配置验证",
    hint: "发布版本须同时覆盖必需的正式检查和对应配置的运行验证记录。",
  },
  deployment_resources_out_of_bounds: {
    title: "资源配额超出目标执行器容量或含非正数",
    hint: "请核对内存、CPU、磁盘字节数和 PIDs 均大于 0 且不超过目标容量。",
  },
  deployment_entry_port_conflict: {
    title: "目标机的入口端口已被其他进程占用",
    hint: "请核对计划中的回环地址和端口，释放端口后重新预检。",
  },
  replan_required: {
    title: "目标环境状态已变化，需要重新生成部署计划",
    hint: "请点击「部署其他版本」或刷新环境后重新生成计划。",
  },
  first_installation_not_empty: {
    title: "首次部署要求目标环境为空环境（没有已运行的旧服务）",
    hint: "当前目标已有残留服务或数据库修订，请先核对环境状态。",
  },
  deployment_secret_reference_unavailable: {
    title: "配置引用的密钥版本在当前环境中不可用或已撤销",
    hint: "请前往环境的「密钥与配置文件」核对或重新录入可用版本。",
  },
  deployment_start_deadline_invalid: {
    title: "计划执行截止时间无效",
    hint: "计划执行截止时间必须晚于服务端当前时间，且不超过 24 小时。",
  },
  deployment_control_revision_conflict: { title: "操作状态已变化，请刷新计划核对停止进度" },
  deployment_operation_closed: { title: "原操作已结束，请刷新计划查看结果" },
  deployment_recovery_unconfirmed: {
    title: "尚未确认停止时的服务状态",
    hint: "请刷新原操作，核对节点、配置和实际运行版本后重新选择。",
  },
  deployment_recovery_migration_unconfirmed: {
    title: "原操作的数据库迁移还没有成功记录",
    hint: "请先核对数据库实际修订和迁移检查结果，避免重复执行迁移。",
  },
  deployment_recovery_incompatible: {
    title: "所选版本与当前数据库不兼容",
    hint: "请刷新部署计划，核对数据库修订和镜像后重新选择可用版本。",
  },
  deployment_step_unsupported: { title: "节点不支持计划中的步骤，请核对 Remote Agent 版本" },
  completion_report_not_available: {
    title: "当前任务尚未生成完成报告",
  },
  full_source_commit_required: {
    title: "源码提交修订必须是完整 commit SHA",
    hint: "源码提交版本号需为 40 位或 64 位小写十六进制完整提交哈希。",
  },
  request_schema_invalid: {
    title: "请求参数结构或格式未通过校验",
    hint: "请检查字段类型、必填项、修订号与哈希格式是否符合协议要求。",
  },
  deployment_configuration_mismatch: {
    title: "所选配置修订不属于当前目标环境绑定",
    hint: "请为该目标环境选择对应绑定的配置修订，或先为该环境创建新的配置修订。",
  },
  human_test_not_active: {
    title: "当前人工测试轮次不处于活跃状态",
    hint: "通过或需修改仅限活跃轮次；若策略允许跳过，可选择「跳过」并填写原因。",
  },
  human_test_assigned_tester_required: {
    title: "仅本轮指定测试者可执行此操作",
    hint: "请使用本轮指定的测试者账户登录，或由具备权限的人员取消后重开轮次。",
  },
  human_test_tester_unavailable: {
    title: "指定的测试者账户不存在或未启用",
    hint: "请输入处于启用状态的测试人员用户 ID。",
  },
  agent_session_work_item_mismatch: {
    title: "该 Session 无法用于当前工作项或非开发角色继续执行",
    hint: "仅开发角色且匹配当前工作项的会话支持沿用原策略继续。",
  },
  agent_epoch_policy_change_requires_new_session: {
    title: "切换模型、推理强度或服务档位需要新建 Session",
    hint: "同一 Agent Session 内模型与推理/档位配置不可修改；如需更换请点击「启动新 Session」。",
  },
  agent_code_reader_unavailable: {
    title: "当前服务端未启用基准源码只读查询工具",
    hint: "协调员需要通过该工具读取项目代码，请检查 Hub Worker 源码存储配置。",
  },
  agent_workspace_sandbox_unavailable: {
    title: "当前安装未启用或暂不可用开发沙箱执行器",
    hint: "请确认开发 Runner 与沙箱环境已就绪后再运行测试、探针或白名单命令。",
  },
  sandbox_exec_executable_not_allowed: {
    title: "命令不在沙箱允许范围内（禁止宿主 Shell 与危险命令）",
    hint: "仅允许在隔离开发容器内执行内置白名单或 cloudhelm.project.json 中 dev_environment.allowed_executables 声明的命令。",
  },
  sandbox_exec_disabled_by_project_descriptor: {
    title: "当前项目配置已禁用沙箱自定义命令执行",
    hint: "如需使用 sandbox_exec，请在 cloudhelm.project.json 中开启 sandbox_exec_enabled。",
  },
  project_descriptor_required: {
    title: "仓库缺少 cloudhelm.project.json 项目描述文件",
    hint: "请在项目根目录补充有效的 cloudhelm.project.json、compose.yaml 及对应 Dockerfile 后再执行构建、沙箱检查或验收。",
  },
  workspace_test_suite_not_declared: {
    title: "项目描述中未声明该测试套件",
    hint: "请核对 cloudhelm.project.json 的 dev_environment.test_commands 列表。",
  },
  workspace_lint_target_not_declared: {
    title: "项目描述中未声明该静态检查目标",
    hint: "请核对 cloudhelm.project.json 的 dev_environment.lint_commands 列表。",
  },
  workspace_http_probe_service_not_declared: {
    title: "项目描述中未声明该 HTTP 探测服务",
    hint: "请核对 cloudhelm.project.json 的 services 或 dev_environment.http_probe_services 配置。",
  },
  workspace_http_probe_service_unavailable: {
    title: "开发容器中的目标服务未运行或暂不可访问",
    hint: "请先确认开发环境已启动且对应服务容器处于运行状态。",
  },
  undeclared_controlled_variable: {
    title: "Compose 中的 ${VAR} 未在 x-cloudhelm 中为当前服务声明",
    hint: "请在 x-cloudhelm.parameters 或 x-cloudhelm.secret_refs 中补齐同服务声明，禁止读取宿主环境变量。",
  },
  workspace_project_descriptor_invalid: {
    title: "cloudhelm.project.json 项目描述文件校验未通过",
    hint: "请根据诊断信息核对 schema_revision 及各目标声明的必填字段，修正后重试。",
  },
  workspace_development_environment_must_be_disposed_before_build: {
    title: "构建前须先销毁当前工作区的开发容器环境",
    hint: "请先销毁开发环境，再提交候选构建。",
  },
  hub_worker_offline: {
    title: "后台 Hub Worker 当前未在线",
    hint: "请检查服务端 Worker 是否已启动，否则异步任务会暂时排队。",
  },
  project_already_exists: {
    title: "该项目 ID 已存在",
    hint: "请更换唯一的项目标识（例如加日期或业务后缀）。",
  },
  git_repository_url_invalid: {
    title: "Git 仓库地址不合法或协议不受支持",
    hint: "支持 HTTPS、ssh:// 或 git@host:org/repo.git 地址；HTTPS 请勿把密码或 Token 写进 URL。",
  },
  empty_repo_unexpected_remote_fields: {
    title: "初始化空白仓库不能同时填写远端地址或凭据",
  },
  project_source_import_already_requested: {
    title: "当前项目已有正在进行的源码导入任务",
    hint: "请稍候片刻并刷新源码列表，等待上一条导入记录完成。",
  },
  git_ref_invalid: {
    title: "Git 分支或引用名称无效",
    hint: "仅允许字母、数字及 . _ / -，禁止以 - 开头或包含 ..。",
  },
  git_import_fetch_failed: {
    title: "Git 拉取失败，未发布源码",
    hint: "请检查仓库地址、访问凭据、网络代理以及填写的分支或标签是否存在后重试。",
  },
  git_push_delivery_mismatch: {
    title: "推送目标与本次交付不符",
    hint: "请核对任务的合入记录、源码仓库和远端分支。",
  },
  git_push_required: {
    title: "合入提交尚未推送",
    hint: "在完成报告中点击「推送远端」。",
  },
  git_push_result_unknown: {
    title: "暂时无法确认推送结果",
    hint: "请检查远端分支和仓库访问权限，等待后台核对原操作。",
  },
  git_push_auth_failed: {
    title: "推送远端仓库认证失败",
    hint: "请确认已选择具备写入权限的 HTTPS Token（如 GitHub PAT 含 Contents 写权限）或 SSH 部署私钥。",
  },
  git_push_non_fast_forward: {
    title: "远端分支存在更新提交，推送被拒绝",
    hint: "请先执行「拉取更新」同步远端提交，或在确认安全的情况下勾选 --force-with-lease 重试。",
  },
  git_push_network_failed: {
    title: "推送远端仓库网络连接失败",
    hint: "请检查 Hub 所在机器的外网连通性或 CLOUDHELM_GIT_PROXY 代理配置。",
  },
  git_push_timeout: {
    title: "推送远端仓库超时",
    hint: "推送超过 120 秒未完成，请检查网络状况后重试。",
  },
  git_push_branch_missing: {
    title: "托管仓库中找不到要推送的分支",
    hint: "请核对本地分支名是否与项目当前托管分支一致。",
  },
  git_push_not_authorized: {
    title: "推送授权已失效",
    hint: "原授权账号权限不足或已变更，请重新提交推送或保存自动推送配置。",
  },
  git_push_failed: {
    title: "推送远端仓库失败",
    hint: "请查看下方脱敏错误详情，确认远端分支保护规则、仓库地址和写权限后重试。",
  },
  project_source_remote_unconfigured: {
    title: "尚未配置远端仓库地址",
    hint: "请填写远端 Git 地址（HTTPS 或 SSH）后再拉取或推送。",
  },
  agent_output_token_limit: {
    title: "模型单次思考/输出达到上限，等待自动续跑",
    hint: "本轮已完成的工具调用已保留，系统将自动续跑并收敛思路继续执行；也可适当降低模型推理强度或调高 max_output_tokens。",
  },
  ssh_host_invalid: {
    title: "远端 SSH 主机地址格式无效",
  },
  ssh_private_key_required: {
    title: "私钥认证模式需要提供有效 SSH 私钥内容",
  },
  ssh_password_required: {
    title: "密码认证模式需要提供 SSH 登录密码",
  },
  ssh_host_key_mismatch: {
    title: "远端主机 SSH 指纹与确认值不匹配（已中止防中间人攻击）",
    hint: "请重新执行主机指纹探测并核对目标服务器真实密钥指纹。",
  },
  ssh_keyscan_failed: {
    title: "无法获取远端主机 SSH 公钥指纹",
    hint: "请检查目标主机 IP、端口、防火墙与 sshd 服务状态。",
  },
  ssh_timeout: {
    title: "SSH 连接或远端引导执行超时",
    hint: "请检查远端网络连通性、apt/uv 安装速度及磁盘空间，然后复核目标节点状态。",
  },
  remote_ssh_bootstrap_failed: {
    title: "远端节点自动引导安装未完成",
    hint: "请确认目标机满足 Linux amd64、systemd + cgroup v2、root 或有效 sudo 权限以及充足磁盘空间。",
  },
  direct_https_hub_url_required: {
    title: "直连模式需要提供 https:// 开头的 Hub 远端通道地址",
  },
  existing_mount_root_required: {
    title: "复用已有挂载目录模式需要提供以 / 开头的绝对路径",
  },
  remote_disk_bytes_too_small: {
    title: "远端存储磁盘配额不得小于 128 MiB",
  },
  target_executor_replacement_active_operation_pending: {
    title: "该远端节点仍有未结束的部署操作，暂不能重新登记执行器",
    hint: "请在「部署批准」查看原操作。如果节点已重启且正在等待停止确认，请维护人员按原操作 ID 核对账本并补报。",
  },
  target_executor_reconciliation_pending: {
    title: "节点仍在维护或重新登记执行器",
    hint: "前往「远端节点」查看维护记录。若正在重新登记，请使用原安装标识、执行器版本和相同参数重试。",
  },
  emergency_approval_requires_human: { title: "请由有项目管理权限的用户确认交还" },
  emergency_maintenance_not_found: { title: "找不到这条维护记录，请刷新节点" },
  emergency_handback_mismatch: { title: "交还记录不匹配，请刷新节点后检查核对编号、恢复结果和资源范围" },
  emergency_already_approved: { title: "Hub 已确认交还，请刷新节点查看目标机确认进度" },
  emergency_binding_invalid: { title: "原部署与当前环境不匹配，请核对节点、环境修订和原操作" },
  emergency_reconciliation_required: {
    title: "Hub 尚未确认可以交还控制权",
    hint: "请核对原操作是否结束、各服务的来源与运行状态、数据库修订和未登记资源。",
  },
  target_executor_reconciliation_request_conflict: {
    title: "当前参数与之前的重新登记请求不一致",
    hint: "继续原请求时，请保持相同的主机指纹和重启选项。",
  },
  target_executor_replacement_mismatch: {
    title: "节点的安装标识或执行器版本已变化",
    hint: "请先核对当前登记的节点信息，再决定是否需要重新登记。",
  },
  remote_executor_reconcile_ledger_busy: {
    title: "节点账本与 Hub 的停止记录尚未核对一致",
    hint: "请核对未结束的步骤、未关闭的许可和已停止的操作 ID。归档清理已提交时，先确认清理结果。",
  },
  remote_executor_reconcile_agent_upgrade_required: {
    title: "远端 Agent 需要更新",
    hint: "请先升级为与 Hub 配套的 Remote Agent 版本，再重试重新登记。",
  },
  remote_executor_stale: {
    title: "远端执行器实例或版本已过期（节点可能已重启）",
    hint: "请先核对维护记录和原部署。确认旧操作已结束或停止，且没有待交还的维护后，再到「远端节点」重新登记。",
  },
  source_import_not_registered: {
    title: "所选源码导入尚未完成登记",
    hint: "请确认后台 Hub Worker 在线，待源码状态变为「已登记」后再提交任务。",
  },
  ready_for_remote_handoff: {
    title: "部署预检通过",
    hint: "批准后将下发到目标节点执行。",
  },
  probe_path_invalid: { title: "HTTP 探测路径无效", hint: "路径必须以 / 开头，不能包含空格或换行符。" },
  probe_expected_statuses_invalid: { title: "预期状态码无效", hint: "请填写 100 至 599 之间且不重复的 HTTP 状态码。" },
  probe_header_invalid: { title: "探测请求头格式无效", hint: "请求头名称仅支持字母、数字、下划线和短横线。" },
  probe_json_assertion_path_invalid: { title: "JSON 断言路径无效", hint: "路径仅支持字母、数字、点号、下划线和短横线。" },
  probe_external_url_invalid: { title: "机外探测地址格式无效", hint: "HTTP 探针请填 http(s):// 地址，TCP 探针请填 tcp://主机:端口。" },
  probe_external_url_required: { title: "机外探测必须填写外部地址" },
  probe_external_url_scheme_invalid: { title: "机外探测地址协议与探针类型不匹配" },
  probe_internal_external_url_unsupported: { title: "机内探测不需要填写外部地址" },
  probe_recovery_too_short: { title: "恢复观察窗口不能短于探测间隔" },
  probe_http_path_required: { title: "HTTP 探针必须填写请求路径" },
  probe_tcp_http_fields_unsupported: { title: "TCP 探针不能配置 HTTP 路径、请求头或内容断言" },
  probe_not_found: { title: "找不到该探针，请刷新后查看" },
  notification_channel_url_invalid: { title: "通知渠道地址无效", hint: "请填写合法的 http:// 或 https:// 地址。" },
  notification_channel_url_required: { title: "该通知渠道必须填写回调地址" },
  notification_channel_url_unsupported: { title: "邮件渠道不需要填写 Webhook 地址" },
  notification_channel_header_invalid: { title: "鉴权请求头名称无效" },
  notification_channel_smtp_invalid: { title: "SMTP 主机或邮箱格式无效" },
  notification_channel_smtp_required: { title: "邮件渠道需要填写 SMTP 主机、端口、发件人和收件人" },
  notification_channel_secret_invalid: { title: "渠道密钥不能为空，且不能包含换行符或空字节" },
  notification_channel_secret_too_large: { title: "渠道密钥超过 16 KiB 上限" },
  notification_channel_secret_required: { title: "启用签名或鉴权请求头时必须填写渠道密钥" },
  notification_channel_not_found: { title: "找不到所选的通知渠道，请刷新列表" },
  notification_channel_ids_duplicate: { title: "通知策略中包含重复的通知渠道" },
  notification_backup_must_differ: { title: "主接收人和备用接收人不能相同" },
  restart_services_duplicate: { title: "重启服务列表中包含重复的服务名" },
  restart_plan_services_mismatch: { title: "重启计划中的服务与现场状态不一致，请刷新后重试" },
  backup_not_found: { title: "找不到该备份记录，请刷新环境备份列表" },
  backup_not_succeeded: { title: "只能从已成功的备份发起还原" },
  backup_not_pending: { title: "该备份不处于待审批状态" },
  backup_delete_forbidden: { title: "正在执行或已删除的备份无法执行删除" },
  restore_not_found: { title: "找不到该还原记录，请刷新列表" },
  restore_not_pending: { title: "该还原记录不处于待审批状态" },
  restore_sha256_mismatch: { title: "还原核对的 SHA-256 摘要与备份记录不一致" },
  restore_environment_revision_mismatch: { title: "目标环境修订已变化，请刷新后重新核对还原条件" },
  environment_busy: { title: "该环境当前有进行中的操作，请等待完成后再试" },
  rollback_target_required: { title: "请先选择要回滚的目标部署或版本" },
  rollback_target_not_found: { title: "找不到对应的历史部署或版本记录" },
  migration_risk_confirmation_required: {
    title: "目标版本与当前数据库迁移版本不一致，需要确认迁移风险",
    hint: "请核对数据库版本差异并勾选风险确认后再生成回滚计划。",
  },
  service_logs_unavailable: { title: "暂时无法读取该服务实时日志，请检查目标节点连接状态" },
  service_not_found: { title: "该环境下没有找到对应服务" },
  release_validation_operation_required: { title: "创建发布版本必须指定已通过的发布验证操作 ID" },
  release_request_invalid: { title: "创建发布版本请求字段不符合要求", hint: "仅需传入 validation_operation_id 和可选 delivery_id。" },
  release_revoked: { title: "该发布版本已撤销，不能用于部署" },
  release_invalid: { title: "该发布版本已失效，不能用于部署", hint: "请核对关联的验收、验证或制品是否已撤销。" },
  validation_revoked: { title: "该发布验证记录已撤销，请重新发起发布验证" },
  source_revision_not_found: { title: "未找到指定的只读源码版本", hint: "请刷新仓库和源码版本列表后重新选择。" },
  repository_not_found: { title: "未找到指定的代码仓库", hint: "请先登记项目仓库或刷新仓库列表。" },
  build_arg_sensitive_value: { title: "编译参数不能包含密钥或敏感值", hint: "运行密钥请改为在部署环境的运行配置中单独绑定。" },
  build_source_revision_required: { title: "直接源码构建需要指定已登记的源码版本" },
  config_confirmation_required: { title: "有服务新增读取了现有密钥或配置文件，需先确认授权后再部署" },
  executor_takeover_pending: {
    title: "新执行器刚接管，尚未完成首次现场采集",
    hint: "请等待目标节点完成新一轮状态上报，再发起变更、重启或修复。",
  },
  partial_interrupted: {
    title: "上次部署更新了部分服务后中断",
    hint: "请核对各服务实际运行的镜像和配置版本，确认后再发起恢复或新部署。",
  },
  pending_first_sample: {
    title: "部署已确认生效，正在等待首轮监测样本",
    hint: "请稍候，系统收到健康探针的首轮有效样本后会更新观察结论。",
  },
  gap: {
    title: "上线监测存在缺口，暂未确认业务持续正常",
    hint: "请查看具体缺口原因并检查环境探针配置或节点连接状态。",
  },
  monitoring_entry_mismatch: {
    title: "监测探针指向的服务或端口与当前部署不一致",
    hint: "请前往环境的「日志与监控 → 探针与通知」核对并更新探针目标服务与端口。",
  },
  monitoring_probe_unconfigured: {
    title: "当前环境尚未启用可用的监测探针",
    hint: "请前往环境的「日志与监控 → 探针与通知」添加并启用健康探针。",
  },
  monitoring_first_sample_failed: {
    title: "上线后的首轮健康探测未通过",
    hint: "请查看探针返回结果与服务日志，排查服务启动或接口异常。",
  },
  monitoring_first_sample_timeout: {
    title: "上线后超时未收到首轮探测样本",
    hint: "请检查目标节点心跳和探针执行是否正常。",
  },
  rollback_database_revision_unverified: {
    title: "无法核实当前数据库版本，已阻止生成回滚计划",
    hint: "请等待节点上报最新的数据库修订记录；如需还原业务数据，请前往「数据备份」发起还原。",
  },
  rollback_database_migration_incompatible: {
    title: "目标版本与当前数据库迁移版本不兼容，已阻止回滚",
    hint: "应用回滚不会回退数据库结构。如需连同数据一起回退，请前往「数据备份」执行恢复。",
  },
  remote_secret_file_permissions_invalid: {
    title: "目标机机密文件权限不符合安全要求，已停止启动",
    hint: "系统不会放宽机密文件权限，请检查容器运行用户与节点挂载目录权限。",
  },
  remote_secret_mount_ownership_unverified: {
    title: "无法核实机密文件挂载属主，已停止启动",
    hint: "请检查容器运行账号和文件属主配置，修复后重新部署。",
  },
  remote_bundle_scope_invalid: {
    title: "步骤请求的密钥或配置文件超出了当前计划允许的范围",
    hint: "请核对版本配置声明并重新生成部署计划。",
  },
  database_prepare_failed: {
    title: "数据库准备阶段执行失败",
    hint: "请检查数据库服务状态、挂载卷和日志输出。",
  },
  database_credentials_unverified: {
    title: "无法核实数据库凭据是否可用",
    hint: "请核对环境绑定的数据库密钥版本与连接状态。",
  },
  database_migration_version_mismatch: {
    title: "迁移完成后数据库版本与预期不一致",
    hint: "请检查 Alembic 迁移脚本及目标库当前版本。",
  },
  observation_missing: {
    title: "缺少目标节点的现场观测记录",
    hint: "请确认节点在线并等待首次上报。",
  },
  observation_stale: {
    title: "目标节点的现场观测已过期",
    hint: "请等待节点重新采集后再核对。",
  },
  observation_unreconciled: {
    title: "目标节点尚未完成容器与资源清点",
    hint: "请等待节点完成本轮核对上报。",
  },
  service_origin_unverified: {
    title: "部分服务的实际版本来源尚未核清",
    hint: "请核对容器镜像、配置标识与来源部署记录。",
  },
  restart_environment_revision_mismatch: {
    title: "环境修订号已变化，请刷新后重新发起重启",
  },
  restart_no_long_running_services: {
    title: "当前环境没有可重启的常驻服务",
    hint: "一次性初始化或迁移服务不能通过环境重启入口重跑。",
  },
  backup_plan_digest_mismatch: {
    title: "备份计划摘要已变化，请刷新后重新核对审批",
  },
  restore_plan_digest_mismatch: {
    title: "还原计划摘要已变化，请刷新后重新核对审批",
  },
  restore_partial_overwrite: {
    title: "还原写入部分数据后中断，已暂停后续覆盖",
    hint: "请先核对已受影响的数据卷和数据库状态，切勿直接重复覆盖。",
  },
  incident_claim_conflict: { title: "故障已被认领或已关闭，请刷新后查看" },
  incident_recovery_incomplete: { title: "尚未满足持续恢复条件，暂不能关闭故障" },
  incident_action_invalid: { title: "不支持的故障操作类型" },
  incident_not_found: { title: "找不到该故障记录，请刷新列表" },
  incident_repair_not_found: { title: "找不到该故障关联的修复任务，请刷新后重新选择" },
  incident_response_conflict: { title: "该处置记录编号已被其他操作占用，请刷新核对" },
  notification_not_found: { title: "找不到对应的通知记录，请刷新故障详情" },
  notification_not_delivered: { title: "该通知尚未确认送达，请先确认结果或发起故障级确认" },
  notification_not_unknown: { title: "该通知状态已确定，无需再次核对" },
  notification_reconciliation_fields_required: { title: "核对结果不明的通知时必须选择核对结论" },
  notification_resolution_unsupported: { title: "当前故障操作不支持填写核对结论" },
  notification_resolution_invalid: { title: "无效的通知核对结论" },
  notification_channel_secret_missing: {
    title: "告警渠道缺少关联的加密密钥",
    hint: "请前往环境「通知与渠道」重新保存该渠道的签名或鉴权密钥。",
  },
  notification_secret_key_unconfigured: { title: "Hub 未配置告警渠道密钥加密文件" },
  notification_secret_key_invalid: { title: "Hub 告警渠道密钥加密文件无效或权限不合规" },
  probe_policy_not_found: { title: "找不到对应的探针策略，请刷新后查看" },
  repair_source_not_deployed: {
    title: "目标环境当前没有已部署的服务，无法定位修复源码",
    hint: "请先确认环境是否完成部署并收到节点上报。",
  },
  repair_source_unverified: {
    title: "部分服务的运行版本来源尚未核清",
    hint: "请先查看目标环境的当前运行态，确认镜像与配置归属后再核对修复来源。",
  },
  repair_source_changed: {
    title: "目标环境的线上版本或观测记录已变化",
    hint: "请重新点击「核对线上版本」获取最新现场信息后再提交。",
  },
  repair_target_services_required: {
    title: "当前环境处于混合版本状态，请先勾选要修复的服务",
    hint: "勾选同一发布版本下受影响的服务后，再重新核对线上版本。",
  },
  repair_services_multiple_releases: {
    title: "所选服务分属不同的发布版本",
    hint: "请只勾选属于同一发布版本的服务；如需修复多个版本，请分别创建修复任务。",
  },
  repair_original_inputs_missing: {
    title: "缺少原构建或源码版本信息，无法自动准备维护分支",
  },
  remediation_budget_exhausted: { title: "自动修复预算已用尽，已转交人工处理" },
  remediation_action_limit_reached: { title: "自动处置已达到次数上限，已转交人工处理" },
  remediation_rework_limit_reached: { title: "自动修复返工次数已达上限，已转交人工处理" },
  remediation_manual_approval_required: { title: "后续处置步骤需要人工审批" },
  remediation_policy_disabled: { title: "项目策略未允许继续自动执行该动作" },
  remediation_no_business_probes: { title: "环境未配置业务探针，无法自动确认业务恢复" },
  remediation_rollback_blocked: { title: "自动回滚因数据库兼容或来源未核清被阻止" },
  remediation_incident_closed: { title: "故障已关闭，停止自动处置" },
};

export function explainCode(raw: string): CodeExplanation {
  const trimmed = raw.trim();
  const baseCode = trimmed.split(" · ")[0].trim();
  if (CODE_EXPLANATIONS[baseCode]) {
    return CODE_EXPLANATIONS[baseCode];
  }
  if (trimmed.startsWith("SyntaxError")) {
    return { title: "JSON 语法错误", hint: trimmed };
  }
  return { title: trimmed };
}
