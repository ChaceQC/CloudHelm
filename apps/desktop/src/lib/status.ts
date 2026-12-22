export type Tone = "neutral" | "info" | "success" | "warn" | "danger";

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
  revoked: { label: "权限已撤销", tone: "danger" },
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
  safely_stopped: { label: "已安全停止", tone: "neutral" },

  // Input validity
  valid: { label: "有效", tone: "success" },
  needs_review: { label: "需复核", tone: "warn" },
  superseded: { label: "已替代", tone: "neutral" },
  open: { label: "待修复", tone: "warn" },
  resolved: { label: "已关闭", tone: "success" },
  blocking: { label: "阻塞", tone: "danger" },
  advisory: { label: "建议", tone: "info" },
  handoff_pending: { label: "等待接管", tone: "info" },
  human_owned: { label: "人工接管中", tone: "warn" },
  return_pending: { label: "等待交还", tone: "info" },
  agent_owned: { label: "已交还 Agent", tone: "success" },

  // Agent Session, Run, Wait, Request
  idle: { label: "空闲", tone: "neutral" },
  queued: { label: "排队中", tone: "info" },
  interrupted: { label: "已中断", tone: "warn" },
  waiting: { label: "等待中", tone: "warn" },
  satisfied: { label: "已完成", tone: "success" },
  closed: { label: "已关闭", tone: "neutral" },
  observed: { label: "已记录", tone: "success" },
  unknown: { label: "结果待核对", tone: "warn" },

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
  approved: { label: "审查通过", tone: "success" },

  // Delivery & Deployment
  approval_pending: { label: "待批准", tone: "warn" },
  awaiting_remote_agent: { label: "等待节点执行", tone: "info" },
  execution_registered: { label: "正在部署", tone: "info" },
  needs_reconciliation: { label: "结果待核对", tone: "warn" },
  succeeded: { label: "部署成功", tone: "success" },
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

export function statusInfo(value: string): StatusInfo {
  return STATUS_META[value] ?? { label: value, tone: "neutral" };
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
  database_transaction_boundary: "等待数据库事务安全结束",
  reconcile_service_transition: "安全结束服务切换并核对实例",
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
  "incident.request": { label: "申请重启、创建修复任务和申请应急预算", group: "发布交付" },
  "incident.approve": { label: "批准重启、紧急排序和应急预算", group: "发布交付" },
  "project.manage": { label: "管理项目设置与角色", group: "项目管理" },
  "fact.archive": { label: "归档延迟到达的记录", group: "项目管理" },
};

export interface CodeExplanation {
  title: string;
  hint?: string;
}

const CODE_EXPLANATIONS: Record<string, CodeExplanation> = {
  actions_not_configured: { title: "该项目尚未配置 GitHub Actions", hint: "请管理员在 Hub 中登记获批的仓库、工作流和提交。" },
  actions_invalid_configuration: { title: "GitHub Actions 配置有误", hint: "请管理员核对 Hub 中的仓库、工作流 ID 和完整提交 SHA。" },
  actions_source_mismatch: { title: "缺少依据，无法核实批准的提交", hint: "请核对项目导入的源码和 Hub 配置的提交 SHA。" },
  actions_target_changed: { title: "GitHub Actions 目标已更改", hint: "请刷新概览。查询原操作时需恢复原仓库、工作流和提交配置。" },
  actions_dispatch_active: { title: "该工作流还有未结束或待核对的触发", hint: "请在 GitHub Actions 中选择原操作，刷新并核对运行结果。" },
  actions_operation_not_found: { title: "当前项目没有这条 GitHub Actions 操作", hint: "请核对项目和操作编号。" },
  workspace_not_materialized: { title: "工作区还没有准备好代码", hint: "请查看工作区准备进度，准备完成后再读取文件。" },
  workspace_operation_pending: { title: "工作区操作还在执行", hint: "请等待原操作返回结果。" },
  workspace_already_materialized: { title: "代码已经准备好，可以读取文件。" },
  agent_workspace_environment_not_ready: { title: "开发环境尚未就绪", hint: "请查看环境启动进度和最近的错误。" },
  agent_workspace_preparing: { title: "正在准备工作区代码，就绪后会自动开始开发。" },
  verification_passed: { title: "正式验收通过" },
  verification_failed: { title: "正式验收未通过", hint: "请打开报告查看未通过的检查项。" },
  verification_unusable: { title: "当前验收报告不可用", hint: "请核对报告对应的候选版本、输入与运行环境。" },
  tool_result_recorded: { title: "工具执行结果已记录" },
  direct_https_hub_url_unreachable: { title: "远端无法直连 Hub", hint: "请填写从目标机可访问且与证书匹配的 HTTPS 地址。" },
  ssh_install_checks_failed: { title: "安装环境检查未通过", hint: "请逐项修复后重新检查。" },
  ssh_authentication_or_probe_failed: { title: "登录或环境检查失败", hint: "请核对 SSH 登录信息和目标机 Bash 环境。" },
  hub_ca_certificate_required: { title: "缺少当前实例的 CA 证书", hint: "请提供该证书或配置 CLOUDHELM_REMOTE_CA_FILE。" },
  secret_reference_invalid: { title: "密钥引用格式有误", hint: "请从节点已上报的版本化引用中选择，切勿输入密码或连接串。" },
  validation_operation_pending: { title: "原验证仍在执行或等待核对", hint: "请刷新并查看原操作，确认结果前不能再次提交。" },
  final_build_unconfirmed: { title: "尚未取得最终构建回执", hint: "请打开原构建操作核对状态。" },
  final_build_failed: { title: "最终构建失败", hint: "请打开构建操作查看原因，修复后再验收。" },
  build_project_delivery_required: { title: "项目缺少交付声明", hint: "请在 cloudhelm.project.json 的 delivery 中填写入口、数据模式和检查编号。" },
  build_site_acceptance_mismatch: { title: "站点检查与登记的验收包不符", hint: "请检查服务键和首页、入口脚本、帮助页三个检查编号。" },
  build_site_recipe_unsupported: { title: "站点构建文件不受支持", hint: "请使用观星手册的离线 Dockerfile，并移除自定义构建参数。" },
  build_site_server_unsupported: { title: "请使用观星手册随附的 nginx.conf" },
  build_site_port_unsupported: { title: "站点需声明一个端口映射，容器端口为 8080" },
  build_site_offline_dependencies_unsupported: { title: "站点暂不支持外部 npm 依赖" },
  deployment_result_not_found: { title: "此项目或所选环境下找不到该记录，请核对编号" },
  probe_service_not_deployed: { title: "探测方式与当前部署不符，请刷新环境后重选" },
  repair_static_site_unsupported: { title: "站点暂不支持自动修复，请从当前部署的提交创建开发任务" },
  repair_renamed_notes_unsupported: { title: "改名便签暂不支持自动修复，请从当前部署的提交创建开发任务" },
  build_node_acceptance_mismatch: { title: "Node 验收包与服务声明不一致", hint: "请选择对应版本，核对 web.home 和 api.status 的服务名。" },
  build_node_recipe_unsupported: { title: "Node 离线构建文件不匹配", hint: "请使用示例中的 Dockerfile 和 health.mjs。" },
  build_node_offline_dependencies_unsupported: { title: "此 Node 配方只支持不依赖外部 npm 包的应用" },
  release_service_order_unsupported: { title: "依赖顺序不受支持", hint: "入口要等待 API 就绪，带库的 API 还要等 PostgreSQL 就绪。" },
  validation_interrupted: { title: "验证中断，尚未找到完整结果", hint: "请按原操作核对执行器与资源，避免重复启动。" },
  verification_round_interrupted: { title: "验收中断，已确认没有在用的验收资源", hint: "请重新发起构建并验收。" },
  verification_resource_stop_unconfirmed: { title: "验收资源回收尚未确认", hint: "请核对原资源服务的停止回执。" },
  hub_url_invalid: {
    title: "Hub 地址格式无效",
    hint: "请输入完整地址，例如 https://hub.example.com 或 http://127.0.0.1:19080（不含路径和参数）。",
  },
  hub_https_or_explicit_loopback_required: {
    title: "仅允许 HTTPS 或已勾选的本机 HTTP 地址",
    hint: "若连接本机 WSL 回环服务（127.0.0.1 / [::1]），请先勾选「允许本机 HTTP 开发接口」。",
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
    hint: "当前桌面端要求配对 p1-hub-api-r28，请检查 Hub 与客户端版本是否一致。",
  },
  access_revoked: {
    title: "当前会话授权已被撤销或变更",
    hint: "旧同步范围和预览窗口已清理，请重新连接以获取最新权限。",
  },
  snapshot_scope_too_large: {
    title: "项目快照超出单次体积或对象上限",
    hint: "Hub 拒绝截断快照，请按具体对象 ID 查询或联系管理员收敛项目规模。",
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
  requirement_scope_incomplete: { title: "请按最新分工逐项确认所有开发工作，排除集成项和已移交的工作" },
  requirement_change_invalid: { title: "请至少选择一项需要修改或复查的工作" },
  requirement_current_writes: {
    title: "任务还有写入未核对，需求暂未变更",
    hint: "请到「操作状态查询」按原操作编号确认写入已结束或安全停止，再提交变更。",
  },
  requirement_assignment_changed: { title: "只有目标不变、依赖项也不受影响的工作，才能选「不受影响」" },
  requirement_profile_mismatch: {
    title: "请按本轮要求核对各项分工和处理方式",
    hint: "文案初版要改两个标题，追加时可保留独立的标签页项。迁移脚本和 ORM 都要改。搜索接口和文档要修改，前端至少要复查，改用 keyword 时也要修改。",
  },
  revision_assets_unavailable: { title: "无法读取本轮便签验收文件，请检查 Hub 安装文件" },
  revision_checks_mismatch: { title: "本轮检查与当前需求不符，请先确认同一题的初始要求，再提交追加要求" },
  search_profile_invalid: { title: "请选择标题搜索、标题和正文搜索或 keyword 演练" },
  search_assets_unavailable: { title: "无法读取便签搜索的验收脚本或样例，请检查 Hub 安装文件" },
  search_checks_mismatch: { title: "当前任务的验收要求与便签项目不符，不能切换搜索检查方式" },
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
  work_plan_path_not_allowed: { title: "有文件不在便签项目的可构建范围内" },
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
    title: "任务可用预算不足",
    hint: "请核对预算上限、已用费用和待核对请求。修复任务可在故障详情的「排队与预算」申请应急预算。",
  },
  evidence_window_in_future: { title: "查询截止时间晚于 Hub 当前时间，请改选过去的时段" },
  investigation_release_missing: { title: "故障发生时没有关联上线版本，请通过日志与指标人工排查" },
  investigation_budget_mismatch: { title: "调查任务已设置总预算，请刷新后沿用原预算" },
  incident_not_active: { title: "故障已恢复或已关闭，无法继续调查" },
  restart_incident_changed: { title: "故障状态已变化，请刷新后核对重启申请" },
  restart_environment_busy: { title: "环境暂不可重启，请核对正在处理的操作、维护状态和上线版本" },
  restart_state_changed: { title: "目标机状态与部署记录不符，请核对各服务、镜像和数据库版本" },
  restart_plan_expired_or_changed: { title: "重启计划已过期或现场发生变化，请重新核对" },
  restart_approval_mismatch: { title: "申请已处理或计划摘要不匹配，请按原操作编号核对" },
  restart_not_found: { title: "找不到这次重启记录，请刷新故障详情" },
  target_observation_missing: { title: "尚未收到目标机上报，请检查节点连接" },
  target_build_not_configured: { title: "尚未接入目标机 Runner，请先在 Hub 运行 connect-runner 并重启 L3 服务" },
  target_build_destination_invalid: { title: "目标机构建需要把镜像保存在本机，请检查 Runner 配置" },
  target_build_node_archive_required: { title: "该版本只有 Hub 镜像，请在目标机重新构建后再部署" },
  target_build_runner_mismatch: { title: "这个版本在另一台 Runner 上构建，请选择当前目标机构建的版本" },
  target_build_installation_mismatch: { title: "构建节点与部署目标不符，请核对环境绑定" },
  target_build_project_mismatch: { title: "当前项目尚未绑定这台构建节点，请核对 Hub 的目标机配置" },
  target_observation_stale: { title: "目标机上报已过期，请等待节点重新上报再核对" },
  target_state_unknown: { title: "目标机尚未核清当前状态，请查看环境和节点记录" },
  repair_environment_busy: { title: "目标机仍在维护或有未完成的操作，请等待核对结果" },
  repair_environment_drift: { title: "发现未登记的资源，请先核对目标环境" },
  repair_observation_changed: { title: "现场已变化或观测超过 60 秒，请重新核对线上版本后提交" },
  repair_release_mismatch: { title: "服务状态或版本不符，请核对前后端、数据库容器和最近一次部署" },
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
  agent_budget_currency_unsupported: {
    title: "当前所选模型计价币种与 Task 预算币种不匹配",
    hint: "请选用同币种、免费或未定价模型配置，或在模型配置页调整该模型定价币种。",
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
    title: "该轮 Agent Run 已被人工取消",
    hint: "所属 Task 仍保持活动；核对在途操作后可随时继续推进或新开 Session。",
  },
  agent_run_cancel_requested: {
    title: "已收到取消请求，正在等待运行中的 Worker 安全停止",
    hint: "Worker 停止并保存已完成历史与请求记录后，状态会自动转为 interrupted 并释放并发锁。",
  },
  agent_run_already_finished: {
    title: "该 Run 已结束，无需取消",
  },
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
    title: "该 Session 还有排队或运行中的 Run，暂不能删除",
    hint: "请先取消正在运行的 Run 或等它结束。",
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
    title: "开发自测/静态检查通过（仅供参考）",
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
  backend_fixed_source_digest_mismatch: {
    title: "后端候选改动超出了参照构建允许范围",
    hint: "在工作项「参照构建支持」中可查看允许修改的文件清单。",
  },
  frontend_fixed_source_digest_mismatch: {
    title: "前端候选改动超出了参照构建允许范围",
    hint: "在工作项「参照构建支持」中可查看允许修改的文件清单。",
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
    hint: "请先到「操作状态查询」确认相关操作已结束或安全停止。",
  },
  human_test_gate_unresolved: {
    title: "策略要求的人工测试尚未通过",
    hint: "请进入「人工测试」标签完成通过或按策略跳过结论。",
  },
  work_item_not_submitted: {
    title: "该工作项尚未处于已提交状态",
    hint: "仅 `submitted` 状态的工作项可以执行结果接受。",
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
    title: "仅项目队列队首条目允许执行合入",
    hint: "项目采用严格 FIFO 集成，请等待前序队首完成合入或撤回。",
  },
  merge_original_candidate_required: {
    title: "入队必须使用工作区生成的原始候选版本",
    hint: "不能使用 `merge-attempt-` 产生的集成尝试候选重新入队。",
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
    title: "提交的运行参数或密钥引用不符合版本要求",
    hint: "请检查参数取值范围和目标节点可用的密钥引用后重试。",
  },
  duplicate_deployment_binding_ids: {
    title: "默认部署环境列表中包含重复项",
  },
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
  project_task_inputs_required: { title: "外部 Git 仓库需选择项目验收包、可写文件和人工测试要求" },
  project_acceptance_unavailable: { title: "无法读取独立验收包，请检查 Hub 安装" },
  source_registration_fact_invalid: {
    title: "源码登记记录与导入结果不一致",
    hint: "请让管理员核对导入记录和托管仓库中的文件清单。",
  },
  source_commit_unavailable: {
    title: "无法读取指定提交",
    hint: "请检查托管仓库是否可读，以及目标分支是否仍包含这个提交。",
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
    hint: "请先在「操作状态查询」确认该构建状态为 `succeeded` 且结果仍然有效。",
  },
  release_verification_incomplete: {
    title: "发布验证证据未覆盖必需检查或缺少运行配置验证",
    hint: "Release 须同时覆盖必需正式检查与准确配置的 `artifact_runtime` 证据。",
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
    title: "首次部署要求目标环境为空基线",
    hint: "当前目标已有残留服务或数据库修订，请先核对环境状态。",
  },
  deployment_secret_reference_unavailable: {
    title: "配置引用的 Secret 版本在目标环境中不可用",
    hint: "请核对目标最近观察的 `available_secret_refs` 列表。",
  },
  deployment_start_deadline_invalid: {
    title: "计划执行截止时间无效",
    hint: "`start_before` 必须晚于服务端当前时间且不超过 24 小时。",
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
    hint: "`source_ref.revision` 需为 40 位或 64 位小写十六进制完整提交哈希。",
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
    hint: "请输入处于启用状态的真实用户 ID (`tester_id`)。",
  },
  agent_session_work_item_mismatch: {
    title: "该 Session 无法用于当前工作项或非开发角色继续执行",
    hint: "仅 `developer` 角色且匹配当前工作项的 Session 支持沿用原策略继续。",
  },
  agent_epoch_policy_change_requires_new_session: {
    title: "切换模型、推理强度或服务档位需要新建 Session",
    hint: "同一 Agent Session 内模型与推理/档位配置不可修改；如需更换请点击「启动新 Session」。",
  },
  agent_workspace_sandbox_unavailable: {
    title: "当前安装未启用或暂不可用开发沙箱执行器",
    hint: "请确认开发 Runner 与沙箱环境已就绪后再运行测试、探针或白名单命令。",
  },
  sandbox_exec_executable_not_allowed: {
    title: "命令不在沙箱白名单内（禁止宿主 Shell 与危险命令）",
    hint: "仅允许在隔离开发容器内以 argv 直传执行白名单工程命令。",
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
    hint: "仅挂起（suspend）不会释放共享宿主重任务槽；请先执行 dispose 销毁开发环境，再提交候选构建。",
  },
  hub_worker_offline: {
    title: "后台 Hub Worker 当前未在线",
    hint: "请先启动 hub-worker（如执行 ./scripts/cloudhelm.sh up），否则异步任务将保持排队。",
  },
  project_already_exists: {
    title: "该项目 ID 已存在",
    hint: "请更换唯一的项目标识（例如加日期或业务后缀）。",
  },
  git_repository_url_invalid: {
    title: "Git 仓库地址不合法或协议不受支持",
    hint: "请填写无需认证的 HTTPS Git 地址，去掉登录凭据、查询参数和片段。",
  },
  git_ref_invalid: {
    title: "Git 分支或引用名称无效",
    hint: "仅允许字母、数字及 . _ / -，禁止以 - 开头或包含 ..。",
  },
  git_import_fetch_failed: {
    title: "Git 拉取失败，未发布源码",
    hint: "确认仓库可直接通过 HTTPS 读取且分支存在后，重新提交导入。",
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
    hint: "请确认后台 Hub Worker 在线，待源码状态变为「已登记 (registered)」后再提交任务。",
  },
  ready_for_remote_handoff: {
    title: "部署预检通过，具备远端执行条件",
    hint: "Remote Agent 拉取计划后会按步骤在线申请执行许可。",
  },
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
