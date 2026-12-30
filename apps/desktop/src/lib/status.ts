import { resolveErrorNotice, type FallbackNoticeEntry, type ResolvedErrorNotice } from "./errorNotice";

export type Tone = "neutral" | "info" | "success" | "warn" | "danger";

export type StatusDomain = "common" | "task" | "run" | "operation" | "deployment" | "review" | "incident" | "config";

export interface StatusInfo {
  label: string;
  tone: Tone;
}

const s = (label: string, tone: Tone): StatusInfo => ({ label, tone });

export const STATUS_META: Record<string, StatusInfo> = {
  disconnected: s("未连接", "neutral"), connecting: s("连接中", "info"), syncing: s("同步中", "info"),
  live: s("实时同步", "success"), offline: s("离线 · 只读", "warn"), revoked: s("登录已失效", "danger"),
  forbidden: s("无权访问项目", "danger"), incompatible: s("协议不兼容", "danger"),
  draft: s("草稿", "neutral"), active: s("进行中", "info"), paused: s("已暂停", "warn"),
  waiting_input: s("等待输入", "warn"), awaiting_reply: s("等待回复", "neutral"), pending: s("待处理", "neutral"), ready: s("已就绪", "info"),
  running: s("推进中", "info"), blocked: s("已阻塞", "warn"), submitted: s("已提交", "info"),
  accepted: s("已接收", "info"), registered: s("已登记", "success"), completed: s("已完成", "success"),
  failed: s("失败", "danger"), cancelled: s("已取消", "neutral"),
  cancellation_requested: s("取消已请求", "warn"), cancel_requested: s("等待停止确认", "warn"),
  suspended: s("已暂停", "warn"), disabled: s("已停用", "neutral"), disposed: s("已销毁", "neutral"),
  closed_unstarted: s("未启动已关闭", "neutral"), ended_reconciled: s("已核对结束", "success"),
  safely_stopped: s("已停止", "neutral"), valid: s("有效", "success"), needs_review: s("需复核", "warn"),
  superseded: s("已替代", "neutral"), open: s("待修复", "warn"), resolved: s("已解决", "success"),
  blocking: s("阻塞", "danger"), advisory: s("建议", "info"), handoff_pending: s("等待接管", "info"),
  human_owned: s("人工接管中", "warn"), return_pending: s("等待交还", "info"), agent_owned: s("Agent 处理中", "info"),
  idle: s("空闲", "neutral"), queued: s("排队中", "info"), interrupted: s("已中断", "warn"),
  waiting: s("等待中", "warn"), satisfied: s("已完成", "success"), closed: s("已关闭", "neutral"),
  observed: s("已记录", "success"), unknown: s("结果待核对", "warn"), proposal_resolved: s("提案已处理", "success"),
  preparing: s("准备中", "info"), awaiting_human: s("等待测试", "warn"), testing: s("人工测试中", "info"),
  expired: s("已过期", "neutral"), passed: s("通过", "success"), changes_requested: s("需修改", "warn"),
  skipped: s("已跳过", "neutral"), not_run: s("未执行", "neutral"),
  awaiting_evidence: s("等待验收", "info"), applying: s("正在合入", "info"), merged: s("已合入", "success"),
  conflict: s("合并冲突", "danger"), withdrawn: s("已撤回", "neutral"), prepared: s("已生成集成候选", "info"),
  approved: s("已批准", "success"), approval_pending: s("待批准", "warn"),
  awaiting_remote_agent: s("等待节点执行", "info"), execution_registered: s("正在部署", "info"),
  needs_reconciliation: s("结果待核对", "warn"), succeeded: s("已完成", "success"),
  failed_known: s("执行失败", "danger"), partially_applied: s("部分服务未完成", "warn"),
  closeout_pending: s("待确认收尾", "warn"), closed_retained: s("已停止（数据保留）", "neutral"),
  awaiting_hub: s("待 Hub 确认交还", "warn"), awaiting_local: s("待目标机确认交还", "info"),
  handed_back: s("控制权已交还", "success"), missing: s("尚未上报", "neutral"), current: s("状态最新", "success"),
  stale: s("上报已过期", "warn"), executor_takeover_pending: s("等待新执行器采集", "warn"),
  stopped: s("已停止", "neutral"), healthy: s("运行正常", "success"), degraded: s("部分降级", "warn"),
  online: s("在线", "success"), never_observed: s("尚未连上", "neutral"), inconclusive: s("结论待定", "warn"),
  effective: s("已确认撤销", "success"), effective_late: s("已确认（超时后完成）", "warn"),
  pending_time_unknown: s("待确认", "warn"), timed_out: s("待确认（已超时）", "danger"),
  deleted: s("已删除", "neutral"), investigating: s("排查中", "warn"), observing: s("观察中", "info"),
  configured: s("已配置", "success"), uninitialized: s("尚未部署", "neutral"), not_deployed: s("尚未部署", "neutral"),
  confirmed: s("已确认生效", "success"), mixed: s("混合版本", "warn"), matched: s("与确认版本一致", "success"),
  retained: s("按计划保留", "info"), transitioning: s("正在切换", "info"),
  partial_interrupted: s("部分服务更新后中断", "warn"), drifted: s("计划外变动", "danger"),
  unverified: s("来源待核实", "warn"), pending_first_sample: s("等待首轮样本", "info"),
  gap: s("监测缺口", "warn"), issued: s("已发许可", "info"), invalidated: s("计划已失效", "neutral"),
  not_started: s("未开始", "neutral"), waiting_action: s("等待处置执行", "info"),
  waiting_observation: s("等待恢复观察", "info"), waiting_human: s("等待人工处理", "warn"),
  recovered: s("已恢复", "success"), delivered: s("已送达", "success"), suppressed: s("已停发", "neutral"),
  in_progress: s("执行中", "info"), retryable_failed: s("失败待重试", "warn"),
  query_pending: s("回查中", "info"), manual_required: s("待人工核对", "warn"),
  manual_confirmed: s("人工确认送达", "success"), manual_failed: s("人工标记失败", "danger"),
  cleanup: s("清理资源中", "info"), finished: s("已结束", "success"),
  reused: s("沿用已有配置", "success"), defaulted: s("使用默认值", "info"),
  invalid: s("校验不通过", "danger"), confirmation_required: s("需确认授权", "warn"),
  unmounted: s("不挂载", "neutral"), waiting_user: s("等待人工处理", "warn"),
  waiting_external: s("等待外部执行", "info"), source_revision: s("已有源码提交", "info"),
  task_merge: s("开发任务合入", "info"), environment_config: s("环境配置问题", "warn"),
  node_or_capacity: s("节点或容量问题", "warn"), repository_code: s("仓库代码问题", "danger"),
};

export const PROBE_SOURCE_LABELS: Record<string, string> = {
  internal_http: "机内 HTTP · Remote Agent",
  external_http: "机外 HTTP · Hub Worker",
  internal_tcp: "机内 TCP · Remote Agent",
  external_tcp: "机外 TCP · Hub Worker",
};

export const INCIDENT_SOURCE_LABELS: Record<string, string> = {
  internal_http: "机内 HTTP 探测", external_http: "机外 HTTP 探测",
  internal_tcp: "机内 TCP 探测", external_tcp: "机外 TCP 探测",
  drift: "版本核对", container: "容器运行状态",
};

export const NOTIFICATION_CHANNEL_TYPE_LABELS: Record<string, string> = {
  webhook: "通用 Webhook", slack: "Slack", feishu: "飞书机器人",
  dingtalk: "钉钉机器人", wecom: "企业微信机器人", email_smtp: "邮件 (SMTP)",
};

export const NOTIFICATION_SIGNING_MODE_LABELS: Record<string, string> = {
  none: "无签名", hmac_sha256: "HMAC-SHA256", feishu_v2: "飞书 v2 签名", dingtalk_v2: "钉钉 v2 签名",
};

export const PROBE_GAP_REASON_LABELS: Record<string, string> = {
  missed_window: "错过采样窗口", node_unreachable: "目标节点失联", sampler_error: "采样器执行异常",
  worker_restart: "后台 Worker 重启", executor_changed: "执行器实例已切换",
  policy_disabled: "探针策略已停用", expired: "探测任务已过期",
};

export const NOTIFICATION_CHANGE_LABELS: Record<string, string> = {
  opened: "新故障", escalated: "升级通知", resolved: "业务已恢复",
  closed: "故障已关闭", remediation_stopped: "自动处置已停止",
};

export const NOTIFICATION_SUPPRESSION_LABELS: Record<string, string> = {
  silenced: "处于静默期", cooldown: "同类故障冷却中",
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
  none: "无需核对", query_pending: "正在向渠道回查", manual_required: "待人工核对送达结果",
  manual_confirmed: "人工已确认送达", manual_failed: "人工已标记失败",
};

export const NOTIFICATION_ATTEMPT_KIND_LABELS: Record<string, string> = {
  send: "发送通知", query: "渠道回查", manual_resolve: "人工核对",
};

export const NOTIFICATION_ATTEMPT_OUTCOME_LABELS: Record<string, string> = {
  in_progress: "执行中", delivered: "已送达", retryable_failed: "失败（待重试）",
  failed: "发送失败", unknown: "送达情况未知", suppressed: "已停发",
  manual_confirmed: "人工确认已送达", manual_failed: "人工标记发送失败",
};

export const INCIDENT_RESPONSE_KIND_LABELS: Record<string, string> = {
  investigation: "只读调查", restart: "服务重启", rollback: "应用回滚",
  restore: "数据恢复", repair: "代码修复", backmerge: "回合并主分支",
};

export const INCIDENT_RESPONSE_ORIGIN_LABELS: Record<string, string> = {
  manual: "人工发起", automatic: "自动触发",
};

export const INCIDENT_REMEDIATION_STATUS_LABELS: Record<string, string> = {
  active: "自动处置进行中", waiting_action: "等待处置动作结束",
  waiting_observation: "等待恢复观察", waiting_human: "等待人工处理",
  stopped: "自动处置已停止", recovered: "业务已恢复",
};

export const INVESTIGATION_ACTION_LABELS: Record<string, string> = {
  request_restart: "建议重启服务", request_rollback: "建议回滚版本",
  request_repair: "建议发起修复", inspect: "建议排查详情", inspect_entry: "建议检查入口配置",
};

export const TASK_STAGE_LABELS: Record<string, string> = {
  starting: "正在启动", planning: "自动拆分分工", developing: "自动开发中",
  awaiting_reply: "等待回复",
  composing: "自动组合代码", verifying: "构建与验收中", merging: "自动合入中",
  completing: "自动完成中", preparing_release: "准备发布中",
  needs_attention: "需要你处理", done: "已完成",
};

export const TASK_ATTENTION_LABELS: Record<string, string> = {
  paused: "任务已暂停", cancelling: "正在取消", failed: "执行失败",
  human_decision: "需求待你拍板", human_handoff: "人工接管中", human_test: "等待人工测试",
  budget_exhausted: "预算已用尽", rework_limit: "自动返工达上限", merge_conflict: "合并冲突待处理",
  input_review: "输入待复核", operation_unknown: "操作结果待核对", blocked: "流程已暂停",
};

export const DELIVERY_KIND_LABELS: Record<"release" | "configuration" | "environment" | "plan", string> = {
  release: "Release", configuration: "配置修订", environment: "环境", plan: "部署计划",
};

export const DOMAIN_STATUS_META: Partial<Record<StatusDomain, Record<string, StatusInfo>>> = {
  deployment: { succeeded: s("部署成功", "success") },
  review: { approved: s("审查通过", "success") },
  incident: { resolved: s("已恢复", "success"), closed: s("已关闭", "neutral") },
  run: { succeeded: s("已完成", "success") },
  operation: { succeeded: s("已完成", "success") },
  config: {
    missing: s("缺失", "warn"), reused: s("沿用已有配置", "success"),
    defaulted: s("使用默认值", "info"), invalid: s("校验不通过", "danger"),
    confirmation_required: s("需确认授权", "warn"), unmounted: s("不挂载", "neutral"),
  },
};

export function statusInfo(value: string, domain: StatusDomain = "common"): StatusInfo {
  return DOMAIN_STATUS_META[domain]?.[value] ?? STATUS_META[value] ?? { label: value, tone: "neutral" };
}

export const AGGREGATE_LABELS: Record<string, string> = {
  task: "任务", agent_run: "Agent 运行", integration: "合并队列", github_actions: "GitHub Actions",
  repository: "代码仓库", source_revision: "源码版本", build: "镜像构建", source_acceptance: "源码验收",
  release_validation: "发布验证", release: "发布版本", delivery: "交付对象", delivery_config: "环境运行配置",
  deployment: "部署执行", deployment_analysis: "部署分析", maintenance: "目标机维护", incident: "项目故障",
  incident_investigation: "故障调查", incident_repair: "故障修复", incident_restart: "服务重启",
  environment_restart: "环境服务重启", environment_backup: "环境备份", environment_restore: "环境还原",
  emergency_priority: "紧急排序", emergency_budget: "应急预算", project: "项目", workspace: "工作区",
  workspace_development_environment: "托管开发环境", human_test: "人工测试", preview: "预览环境",
};

const JUMPABLE_AGGREGATES = new Set([
  "task", "integration", "delivery", "release", "deployment_plan", "deployment",
  "delivery_config", "maintenance", "github_actions", "incident", "incident_repair",
]);

export function canJumpEvent(ev: { aggregate_kind: string; aggregate_id: string }): boolean {
  return JUMPABLE_AGGREGATES.has(ev.aggregate_kind);
}

export const ROLE_LABELS: Record<string, string> = {
  coordinator: "协调者", developer: "开发", verifier: "验证者", reviewer: "审查者",
  operator: "运维操作者", deployment_planner: "部署分析", tester: "测试者", deployment_approver: "部署批准人",
};

export const RUN_OUTCOME_LABELS: Record<string, string> = {
  tool_requests: "等待工具调用", waiting_condition: "等待外部长操作",
  submitted: "已提交工作项结果", continue_required: "已达本轮上限 · 待继续",
};

export const STEP_KIND_LABELS: Record<string, string> = {
  artifact_prepare: "制品准备与加载", runtime_input_check: "运行输入与环境核对",
  database_migrate: "数据库迁移", service_update: "服务更新与切换",
  health_verify: "健康持续观察", approved_compensation: "按计划恢复服务",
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
  description?: string;
  hint?: string;
}

/** 发布验证、自动打包与远端运行常见错误码的中文说明与排查建议。 */
export const CODE_EXPLANATIONS: Record<string, CodeExplanation> = {
  release_validation_step_unconfirmed: {
    title: "发布验证步骤未确认",
    description: "临时验证容器在启动服务或健康检查阶段未通过确认，未能生成 Release",
    hint: "查看下方失败步骤与容器日志（常见原因：容器监听端口、健康探针路径或权限异常），修复代码后重新发起验证。",
  },
  release_validation_service_unconfirmed: {
    title: "验证容器服务状态异常",
    description: "验证容器未能保持运行或版本/配置核对不一致",
    hint: "检查容器退出码与启动日志，确认入口命令和配置无误后重试。",
  },
  release_validation_health_incomplete: {
    title: "健康检查采样未达标",
    description: "验证容器健康探针未在规定窗口内连续通过",
    hint: "检查健康检查路径、端口和启动耗时后重试。",
  },
  release_validation_migration_unconfirmed: {
    title: "验证阶段数据库迁移未确认",
    description: "临时验证环境的数据库迁移未能确认达到目标版本",
    hint: "检查迁移脚本执行日志与数据库连接配置，修复后重新发起验证。",
  },
  release_validation_cleanup_unconfirmed: {
    title: "验证环境清理结果待核对",
    description: "发布验证已结束，但临时容器或网络资源是否清理干净尚未确认",
    hint: "先核对本次验证操作状态，确认无残留容器后再决定是否重新发起验证。",
  },
  release_validation_state_changed: {
    title: "发布验证状态已变化",
    description: "操作期间关联的构建、配置或验证记录已被更新，当前验证结果不再适用",
    hint: "刷新最新交付状态，基于最新构建记录重新发起发布验证。",
  },
  release_validation_reconciliation_required: {
    title: "发布验证结果待核对",
    description: "验证节点中断或响应超时，目前无法确认临时验证容器的最终执行结果",
    hint: "先刷新核对节点上报结果，确认原操作已停止后再决定是否重试。",
  },
  release_validation_failed: {
    title: "发布验证未通过",
    description: "发布前临时容器运行验证失败，未能生成 Release",
    hint: "结合下方失败步骤和容器日志排查启动、依赖或健康检查问题，修复后重试。",
  },
  release_validation_revoked: {
    title: "发布验证已撤销",
    description: "原发布验证结果已失效或被撤销，不能继续用于生成 Release",
    hint: "确认最新构建与验收记录有效后，重新发起一次发布验证。",
  },
  release_autopilot_failed: {
    title: "自动打包 Release 失败",
    description: "任务已完成，但自动触发发布验证或打包 Release 步骤失败",
    hint: "查看对应的发布验证与构建记录，排查原因后重试创建 Release。",
  },
  release_action_required: {
    title: "打包 Release 需要人工处理",
    description: "任务已完成，但当前缺少自动打包条件或发起权限，需手动确认后继续",
    hint: "检查项目发布策略、账号权限及验证结果，在交付详情或版本库中继续处理。",
  },
  remote_health_failed: {
    title: "容器健康检查失败",
    description: "服务进程已启动，但健康探针返回失败或超时未就绪",
    hint: "核对服务监听地址（如 0.0.0.0）、端口、健康检查路径及启动耗时，并查看容器日志。",
  },
  remote_service_failed: {
    title: "容器服务启动失败",
    description: "目标容器在启动过程中退出或无法保持运行状态",
    hint: "查看下方容器退出码、OOM 标记与末尾日志，排查启动命令、环境变量或依赖异常。",
  },
};

function toFallbackEntry(entry: CodeExplanation | undefined): FallbackNoticeEntry | undefined {
  if (!entry) return undefined;
  const parts = [entry.description, entry.hint]
    .map(part => part?.trim())
    .filter((part): part is string => Boolean(part));
  const mergedHint = parts.length > 1
    ? `${parts[0].replace(/[。！？]+$/, "")}。${parts[1]}`
    : parts[0];
  return mergedHint ? { title: entry.title, hint: mergedHint } : { title: entry.title };
}

/** 结合任务状态与错误码返回更准确的中文提醒标签，避免已收尾任务的发布失败被误标为「流程已暂停」。 */
export function formatTaskAttentionLabel(
  attention: { kind: string; code?: string | null },
  taskState?: string | null,
): string {
  const code = (attention.code ?? "").trim();
  const isReleaseCode =
    code.startsWith("release_validation_")
    || code === "release_autopilot_failed"
    || code === "release_action_required";

  if (isReleaseCode || (taskState === "completed" && attention.kind === "blocked")) {
    if (code === "release_validation_revoked") return "发布验证已撤销";
    if (code === "release_validation_cleanup_unconfirmed") return "验证清理待核对";
    if (code === "release_autopilot_failed" || code === "release_action_required") return "自动打包失败";
    return "发布验证未通过";
  }

  return TASK_ATTENTION_LABELS[attention.kind] ?? "需处理";
}

/** 仅保留纯桌面端与 Tauri 原生桥接层的本地错误码；后端业务错误说明统一由后端接口返回。 */
const LOCAL_CLIENT_ERRORS: Record<string, FallbackNoticeEntry> = {
  hub_unreachable: { title: "无法连接到 Hub 服务", hint: "请确认 Hub 地址可达、服务已启动并检查本地网络。" },
  hub_url_invalid: { title: "Hub 地址格式无效", hint: "请输入完整的 https:// 地址（本机调试可勾选开发回环地址）。" },
  hub_https_or_explicit_loopback_required: { title: "远程 Hub 必须使用 HTTPS 连接", hint: "仅本机 127.0.0.1 / ::1 在勾选开发模式时允许使用 HTTP。" },
  hub_client_unavailable: { title: "桌面端网络客户端初始化失败", hint: "请重启桌面客户端后重试。" },
  credential_store_unavailable: { title: "无法访问本机系统凭据库", hint: "请检查 Windows 凭据管理器状态后重试。" },
  credential_delete_failed: { title: "清除本机保存的凭据失败", hint: "可在 Windows 凭据管理器中手动清理旧记录。" },
  refresh_token_invalid: { title: "登录凭据无效", hint: "本机保存的登录凭据无法验证，请重新输入密码或使用配对码登录。" },
  refresh_token_expired: { title: "登录已过期", hint: "长时间未登录导致会话已过期，请重新输入密码登录。" },
  refresh_token_revoked: { title: "该账号的登录已失效", hint: "会话已在服务端退出或被吊销，请重新登录。" },
  refresh_token_reused: { title: "检测到异常的会话刷新，已自动退出", hint: "为保护账号安全，当前会话已失效，请重新输入密码登录。" },
  saved_session_unavailable: { title: "本机没有可用的免密登录凭据", hint: "请重新输入密码或使用配对码登录此账号。" },
  saved_account_not_found: { title: "找不到该已保存账号", hint: "该账号可能已被移除，请刷新列表或使用其他账号登录。" },
  session_unavailable: { title: "本地会话状态不可用", hint: "请重启桌面端后重新登录。" },
  window_not_trusted: { title: "当前窗口不在受信任来源范围内", hint: "请通过正式安装的 CloudHelm 桌面端操作。" },
  route_not_allowed: { title: "桌面端拦截了未登记的接口路径", hint: "请确认桌面端与 Hub 服务端处于同一版本。" },
  request_unconfirmed: { title: "请求已发出但未收到服务端确认", hint: "请先在顶部待确认列表核对结果，避免重复提交。" },
  response_unconfirmed: { title: "读取服务端响应时连接中断", hint: "请刷新页面或核对操作历史确认实际结果。" },
  response_too_large: { title: "服务端响应内容超过本地大小上限" },
  response_schema_invalid: { title: "服务端返回的数据格式异常", hint: "请检查 Hub 反代配置与接口版本是否一致。" },
  command_journal_unavailable: { title: "无法读写本机命令账本", hint: "请检查本机磁盘空间与桌面端数据目录权限。" },
  command_journal_full: { title: "待确认命令数量已达本机上限", hint: "请先核对并清理顶部待确认操作后再继续提交。" },
  command_journal_invalid: { title: "本机命令账本记录损坏", hint: "请联系管理员核对最近操作后清理异常记录。" },
  command_unconfirmed: { title: "该命令尚未收到服务端确认，暂不能清除" },
  command_too_large: { title: "提交的数据超过单次请求体积上限" },
  original_command_unresolved: { title: "该操作已有未确认的同键请求", hint: "请先核对上次请求结果，不要重复提交。" },
  original_command_unavailable: { title: "本机账本中找不到原待确认操作" },
  original_receipt_conflict: { title: "服务端返回结果与本机记录不一致", hint: "请刷新项目状态核对实际结果。" },
  preview_route_unavailable: { title: "当前预览环境暂不可打开", hint: "请确认预览环境已就绪且网络策略允许访问。" },
  preview_window_unavailable: { title: "无法打开独立预览窗口", hint: "请确认本机已安装 Microsoft Edge WebView2 运行时。" },
  preview_isolation_unavailable: { title: "无法建立预览窗口隔离保护，已阻止打开" },
  preview_platform_unsupported: { title: "当前系统暂不支持独立隔离预览窗口" },
  git_repository_url_invalid: { title: "Git 仓库地址格式不安全或不受支持", hint: "仅支持不含明文凭据的 https://、ssh:// 或 SCP 风格地址。" },
  secret_reference_invalid: { title: "密钥引用格式无效", hint: "请使用 secret://<路径>@v<版本号> 格式。" },
  external_url_invalid: { title: "外部链接格式无效" },
  external_url_scheme_not_allowed: { title: "仅允许在系统浏览器打开 http/https 链接" },
  subscription_invalid: { title: "实时事件订阅参数无效" },
  offline: { title: "实时连接已断开，当前处于离线只读状态" },
  incompatible: { title: "桌面端与服务端实时协议不兼容", hint: "请将两端升级到同一版本。" },
};

export function explainError(error: unknown): ResolvedErrorNotice {
  return resolveErrorNotice(error, code => toFallbackEntry(CODE_EXPLANATIONS[code]) ?? LOCAL_CLIENT_ERRORS[code]);
}

export function explainCode(raw: string): CodeExplanation {
  const trimmed = raw.trim();
  const direct = CODE_EXPLANATIONS[trimmed] ?? CODE_EXPLANATIONS[trimmed.split(" · ")[0].trim()];
  if (direct) {
    return {
      title: direct.title,
      ...(direct.description ? { description: direct.description } : {}),
      ...(direct.hint ? { hint: direct.hint } : {}),
    };
  }
  const notice = explainError(raw);
  return notice.hint ? { title: notice.title, hint: notice.hint } : { title: notice.title };
}

/**
 * 判断任务是否真正走完全流程可以归入「已收尾」：
 * - 已取消直接算已收尾；
 * - 代码开发完成（completed）但后续发布验证仍在运行（preparing_release）或失败待处理（attention / needs_attention）时，
 *   全流程尚未结束，必须继续留在「进行中」，不能藏进「已收尾」。
 */
export function isClosedTask(item: {
  state: string;
  stage?: string | null;
  attention?: unknown;
}): boolean {
  if (item.state === "cancelled") return true;
  if (item.state !== "completed") return false;
  if (item.attention) return false;
  if (item.stage && item.stage !== "done") return false;
  return true;
}
