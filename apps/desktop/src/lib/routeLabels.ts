interface RouteRule {
  test: (route: string, method: string) => boolean;
  action: string;
  accepted?: string;
  completed?: string;
}

const r = (
  test: (route: string, method: string) => boolean,
  action: string,
  completed?: string,
  accepted?: string,
): RouteRule => ({ test, action, completed, accepted });

const ROUTE_RULES: RouteRule[] = [
  // 认证与配对
  r(p => p === "/api/auth/pairing-codes", "生成一次性配对码", "已生成一次性配对码"),

  // 项目与权限
  r((p, m) => p === "/api/projects" && m === "POST", "创建项目", "项目已创建"),
  r((p, m) => /^\/api\/projects\/[^/]+$/.test(p) && m === "PATCH", "更新项目信息", "项目信息已更新"),
  r(p => p.endsWith("/automation-settings"), "保存自动化设置", "自动化设置已保存"),
  r(p => p.includes("/role-bindings/revoke"), "撤销成员角色", "已撤销成员角色"),
  r(p => p.includes("/role-bindings") || p.includes("/members"), "授予成员角色", "已授予成员角色"),
  r(p => p.includes("/repositories/") && p.endsWith("/fetches"), "同步远端代码", "远端代码已同步", "代码同步已受理"),
  r(p => p.includes("/repositories/") && p.endsWith("/pushes"), "推送代码到远端", "代码已推送到远端", "代码推送已受理"),
  r(p => p.includes("/repositories/") && p.endsWith("/push-config"), "保存远端推送配置", "推送配置已保存"),
  r(p => p.endsWith("/repositories"), "登记代码仓库", "代码仓库已登记"),
  r(p => p.includes("/deployment-analyses/") && p.endsWith("/adoptions"), "采纳部署配置建议", "已采纳部署配置建议"),
  r(p => p.includes("/deployment-analyses/") && p.endsWith("/cancel"), "取消部署分析", "已取消部署分析"),
  r(p => p.endsWith("/deployment-analyses"), "发起部署分析", "部署分析已完成", "部署分析已发起"),
  r(p => p.endsWith("/deployment-requirements"), "分析部署配置要求", "部署配置要求已读取"),
  r(p => p.endsWith("/verification-environments"), "准备验证环境", "验证环境已就绪", "验证环境准备已受理"),
  r(p => p.endsWith("/verification-impacts"), "评估验收影响范围", "验收影响范围已评估"),

  // 任务与协作
  r(p => p.endsWith("/project-tasks") || /^\/api\/projects\/[^/]+\/tasks$/.test(p), "创建研发任务", "研发任务已创建"),
  r(p => p.includes("/tasks/") && p.endsWith("/start"), "启动研发任务", "研发任务已启动", "研发任务已启动"),
  r(p => p.includes("/tasks/") && p.endsWith("/pause"), "暂停研发任务", "研发任务已暂停"),
  r(p => p.includes("/tasks/") && p.endsWith("/resume"), "恢复研发任务", "研发任务已恢复", "研发任务已恢复"),
  r(p => p.includes("/tasks/") && p.endsWith("/cancel"), "取消研发任务", "研发任务已取消", "任务取消请求已提交"),
  r(p => p.includes("/tasks/") && p.endsWith("/delete"), "删除研发任务", "研发任务已删除"),
  r(p => p.includes("/tasks/") && p.endsWith("/complete"), "完成研发任务", "研发任务已完成"),
  r(p => p.includes("/tasks/") && p.endsWith("/reconcile"), "核对任务状态", "任务状态已核对"),
  r(p => p.includes("/tasks/") && p.endsWith("/requirement-revisions"), "提交需求变更", "需求变更已提交"),
  r(p => p.includes("/tasks/") && p.endsWith("/compositions"), "代码组合联调", "代码组合联调已完成", "代码组合联调已启动"),
  r(p => p.includes("/work-items") && p.endsWith("/accept"), "接受工作项结果", "已接受工作项结果"),
  r(p => p.includes("/tasks/") && p.endsWith("/rework/resolve"), "关闭返工问题", "返工问题已关闭"),
  r(p => p.includes("/tasks/") && p.endsWith("/rework/receive"), "登记返工修复", "返工修复已登记", "返工修复已受理"),
  r(p => p.includes("/tasks/") && p.endsWith("/rework"), "发起返工修复", "返工修复已发起", "返工修复已发起"),
  r(p => p.includes("/rework-issues/") && p.endsWith("/close"), "关闭返工问题", "返工问题已关闭"),
  r(p => p.includes("/tasks/") && p.endsWith("/candidates"), "生成候选版本", "候选版本已生成", "候选版本生成已受理"),
  r(p => p.includes("/tasks/") && p.endsWith("/workspaces"), "分配任务工作区", "任务工作区已分配", "工作区分配已受理"),
  r(p => p.includes("/tasks/") && p.endsWith("/final-verifications"), "发起正式验收", "正式验收已完成", "正式验收已发起"),
  r(p => p.includes("/tasks/") && p.endsWith("/verification-runs"), "发起验证检查", "验证检查已完成", "验证检查已发起"),
  r(p => p.includes("/tasks/") && p.endsWith("/verification-selection"), "保存验证范围", "验证范围已保存"),
  r(p => p.includes("/tasks/") && p.endsWith("/review-runs"), "发起代码审查", "代码审查已完成", "代码审查已发起"),

  // Agent 会话与推进
  r((p, m) => /^\/api\/tasks\/[^/]+\/agent-sessions\/[^/]+\/messages$/.test(p) && m === "POST", "发送会话消息", "会话消息已发送", "会话消息已发送"),
  r((p, m) => /^\/api\/tasks\/[^/]+\/agent-sessions\/[^/]+\/messages\/[^/]+$/.test(p) && m === "PATCH", "修改待发消息", "待发消息已修改"),
  r((p, m) => /^\/api\/tasks\/[^/]+\/agent-sessions\/[^/]+\/messages\/[^/]+$/.test(p) && m === "DELETE", "撤回待发消息", "待发消息已撤回"),
  r((p, m) => /^\/api\/tasks\/[^/]+\/agent-sessions\/[^/]+\/stop$/.test(p) && m === "POST", "停止会话", "会话已停止", "已提交停止会话请求"),
  r(p => p.includes("/agent-sessions/") && p.endsWith("/delete"), "删除 Agent 会话", "Agent 会话已删除"),
  r(p => p.includes("/agent-sessions/") && p.endsWith("/reply"), "发送人工回复", "人工回复已发送", "人工回复已发送"),
  r(p => p.includes("/agent-sessions/") && p.endsWith("/runs"), "启动 Agent 执行", "Agent 执行已启动", "Agent 执行已启动"),
  r(p => p.includes("/agent-sessions"), "启动 Agent 会话", "Agent 会话已启动", "Agent 会话已启动"),
  r(p => p.includes("/agent-runs/") && p.endsWith("/cancel"), "停止 Agent 执行", "已请求停止 Agent 执行", "已提交停止 Agent 请求"),
  r(p => p.includes("/agent-runs"), "推进 Agent 执行", "Agent 执行已启动", "Agent 执行已受理"),
  r(p => p.includes("/budget"), "更新预算额度", "预算额度已更新"),

  // 工作区、预览与人工测试（具体子路由必须排在通配路由前）
  r(p => p.includes("/workspaces/") && p.endsWith("/confirm-input"), "确认人工工作区改动", "人工工作区改动已确认"),
  r(p => p.includes("/workspaces/") && p.endsWith("/handoffs"), "工作区交接", "工作区交接已完成", "工作区交接已受理"),
  r(p => p.includes("/workspaces/") && p.endsWith("/handoff"), "人工接管工作区", "已接管工作区", "人工接管请求已受理"),
  r(p => p.includes("/workspaces/") && p.endsWith("/return"), "交还工作区给 Agent", "已交还工作区"),
  r(p => p.includes("/workspaces/") && p.endsWith("/materialize"), "同步工作区改动", "工作区改动已同步", "工作区同步已受理"),
  r(p => p.includes("/workspaces/") && p.endsWith("/candidates"), "生成候选版本", "候选版本已生成", "候选版本生成已受理"),
  r(p => p.includes("/workspaces/") && p.endsWith("/editor"), "打开工作区编辑器", "已打开工作区编辑器"),
  r(p => p.includes("/workspaces/") && p.endsWith("/files"), "保存工作区文件", "工作区文件已保存"),
  r(p => p.includes("/development-environments/") && (p.endsWith("/suspend") || p.endsWith("/pause")), "暂停开发环境", "开发环境已暂停", "开发环境暂停已受理"),
  r(p => p.includes("/development-environments/") && p.endsWith("/resume"), "恢复开发环境", "开发环境已恢复", "开发环境恢复已受理"),
  r(p => p.includes("/development-environments/") && (p.endsWith("/reset-data") || p.endsWith("/reset")), "重置开发环境数据", "开发环境数据已重置", "数据重置已受理"),
  r(p => p.includes("/development-environments/") && p.endsWith("/dispose"), "销毁开发环境", "开发环境已销毁", "开发环境销毁已受理"),
  r(p => p.includes("/development-environments"), "准备托管开发环境", "托管开发环境已就绪", "托管开发环境已受理"),
  r(p => p.endsWith("/candidate-previews") || p.endsWith("/development-previews"), "启动应用预览", "应用预览已启动", "应用预览启动已受理"),
  r(p => p.includes("/preview-environments/") && p.endsWith("/stop"), "停止应用预览", "应用预览已停止", "停止应用预览已受理"),
  r(p => p.includes("/preview-authorizations/") && p.endsWith("/revoke"), "撤销预览访问权限", "预览访问权限已撤销"),
  r(p => p.includes("/preview-environments/") && p.endsWith("/revoke"), "撤销预览访问权限", "预览访问权限已撤销"),
  r(p => p.includes("/human-tests/") && p.endsWith("/activity"), "标记仍在核验", "已标记仍在核验"),
  r(p => p.includes("/human-tests/") && p.endsWith("/ready"), "确认进入人工测试", "已确认进入人工测试"),
  r(p => p.includes("/human-tests/") && p.endsWith("/renew"), "续期人工测试", "人工测试已续期"),
  r(p => p.includes("/human-tests/") && (p.endsWith("/conclusion") || p.endsWith("/conclude")), "提交人工测试结论", "人工测试结论已提交"),
  r(p => p.includes("/human-tests/") && p.endsWith("/cancel"), "取消本轮人工测试", "本轮人工测试已取消"),
  r(p => p.includes("/human-tests/") && p.endsWith("/yield"), "让出测试环境资源", "已让出测试环境资源"),
  r(p => p.endsWith("/human-tests"), "发起人工测试", "人工测试已发起", "人工测试已发起"),
  r(p => p.includes("/verifications"), "发起正式验收", "正式验收已完成", "正式验收已发起"),

  // 合并队列与 GitHub Actions
  r(p => p.includes("/merge-queue/") && (p.endsWith("/review") || p.endsWith("/reviews")), "提交合并审查结论", "合并审查结论已提交"),
  r(p => p.includes("/merge-queue/") && (p.endsWith("/advance") || p.endsWith("/execute")), "推进合入主分支", "已合入主分支", "合入主分支已受理"),
  r(p => p.includes("/merge-queue/") && p.endsWith("/withdraw"), "撤回合并请求", "合并请求已撤回"),
  r(p => p.includes("/merge-queue"), "加入合并队列", "已加入合并队列", "合并队列请求已受理"),
  r(p => p.includes("/github-actions/link"), "关联 GitHub Actions", "已关联 GitHub Actions"),
  r(p => p.includes("/github-actions/dispatch"), "触发 GitHub Actions", "已触发 GitHub Actions", "GitHub Actions 已触发"),
  r(p => p.includes("/github-actions/") && p.endsWith("/refresh"), "刷新 GitHub Actions 状态", "GitHub Actions 状态已刷新"),

  // 发布、部署计划与环境
  r(p => p.endsWith("/prepare-deployment"), "准备部署计划", "部署计划已准备", "部署准备已受理"),
  r(p => p.includes("/deployment-plans/") && p.endsWith("/approvals"), "批准部署计划", "部署计划已批准", "部署执行已启动"),
  r(p => p.includes("/deployment-plans/") && p.endsWith("/preflight"), "执行部署前预检", "部署前预检已完成"),
  r(p => p.includes("/deployment-plans/") && p.endsWith("/readiness"), "检查部署前置条件", "部署前置检查已完成"),
  r(p => p.includes("/deployment-operations/") && p.endsWith("/cancel"), "申请停止部署", "停止部署请求已生效", "停止部署请求已提交"),
  r(p => p.includes("/deployment-plans/") && p.endsWith("/cancel"), "申请停止部署", "停止部署请求已生效", "停止部署请求已提交"),
  r(p => p.includes("/deployment-plans/") && p.endsWith("/closeout"), "核对停止部署结果", "停止部署结果已核对"),
  r(p => p.includes("/deployment-plans/") && p.endsWith("/rework"), "发起部署返工", "部署返工任务已创建", "部署返工已受理"),
  r(p => p.endsWith("/deployment-plans"), "生成部署计划", "部署计划已生成"),
  r(p => p.endsWith("/rollbacks"), "触发版本回滚", "回滚计划已生成", "版本回滚已触发"),
  r(p => p.endsWith("/builds"), "发起镜像构建", "镜像构建已完成", "镜像构建已受理"),
  r(p => p.endsWith("/source-verifications"), "发起独立测试", "独立测试已完成", "独立测试已启动"),
  r(p => p.includes("/source-acceptances/") && p.endsWith("/revoke"), "撤销源码验收记录", "源码验收记录已撤销"),
  r(p => p.endsWith("/source-acceptances"), "登记源码验收结果", "源码验收结果已登记"),
  r(p => p.includes("/repositories/") && p.endsWith("/changes"), "保存项目文件修改", "项目文件修改已提交"),
  r(p => p.includes("/repositories/") && p.endsWith("/files/upload"), "上传项目文件", "项目文件已上传"),
  r(p => p.endsWith("/repositories/import-upload"), "上传代码初始化仓库", "仓库已创建"),
  r(p => p.includes("/workspaces/") && p.endsWith("/quick-edit"), "保存工作区文件", "工作区文件已保存"),
  r(p => p.includes("/workspaces/") && p.endsWith("/files/upload"), "上传工作区文件", "工作区文件已上传"),
  r(p => p.includes("/release-validations/") && p.endsWith("/revoke"), "撤销发布验证", "发布验证已撤销"),
  r(p => p.endsWith("/release-validations"), "发起发布验证", "发布验证已完成", "发布验证已受理"),
  r(p => p.includes("/releases/") && p.endsWith("/revoke"), "撤销发布版本", "发布版本已撤销"),
  r(p => p.endsWith("/releases"), "创建发布版本", "发布版本已创建"),
  r(p => p.endsWith("/deliveries"), "发起自动交付", "自动交付已发起", "自动交付已启动"),
  r(p => p.endsWith("/configurations"), "保存环境运行配置", "环境运行配置已保存"),
  r(p => p.endsWith("/preauthorization"), "更新环境预授权", "环境预授权已更新"),
  r(p => p.includes("/secrets/") && p.endsWith("/revoke"), "撤销环境密钥", "环境密钥已撤销"),
  r(p => p.endsWith("/secrets"), "登记环境密钥", "环境密钥已登记"),
  r(p => p.endsWith("/config-files"), "上传环境配置文件", "环境配置文件已上传"),
  r(p => p.includes("/backups/") && p.endsWith("/approve"), "批准数据备份", "数据备份已批准", "数据备份已启动"),
  r(p => p.includes("/backups/") && p.endsWith("/delete"), "删除数据备份", "数据备份已删除"),
  r(p => p.includes("/backups/") && p.endsWith("/restore"), "发起数据还原", "数据还原已发起", "数据还原已受理"),
  r(p => p.includes("/restores/") && p.endsWith("/approve"), "批准数据还原", "数据还原已批准", "数据还原已启动"),
  r(p => p.endsWith("/backups"), "发起数据备份", "数据备份已发起", "数据备份已受理"),
  r(p => p.includes("/probes/trials"), "试跑健康探针", "健康探针试跑已完成"),
  r(p => p.includes("/probes/") && p.endsWith("/delete"), "删除健康探针", "健康探针已删除"),
  r(p => p.includes("/probes"), "保存健康探针配置", "健康探针配置已保存"),
  r(p => p.includes("/notification-channels/") && p.endsWith("/delete"), "删除告警渠道", "告警渠道已删除"),
  r(p => p.includes("/notification-channels/") && p.endsWith("/test"), "发送测试通知", "测试通知已发送"),
  r(p => p.includes("/notification-channels"), "保存告警渠道", "告警渠道已保存"),
  r(p => p.includes("/notification-policy") || p.includes("/notifications/policy"), "保存告警通知策略", "告警通知策略已保存"),
  r(p => p.endsWith("/environments"), "绑定部署环境", "部署环境已绑定"),
  r(p => p.includes("/registry-credentials"), "更新镜像仓库凭据", "镜像仓库凭据已更新"),
  r(p => p.includes("/remote-targets") || p.includes("/targets/"), "更新远端节点配置", "远端节点配置已更新"),
  r(p => p.includes("/emergency-maintenance/") && p.endsWith("/approvals"), "审批本机应急维护", "本机应急维护已审批"),
  r(p => p.includes("/maintenance") || p.includes("/emergency"), "更新本机应急状态", "本机应急状态已更新"),
  r(p => p.includes("/resource-reservations"), "更新资源预留", "资源预留已更新"),

  // 故障与运维
  r(p => p.includes("/restarts/quick-approve") || (p.includes("/restarts/") && p.endsWith("/approve")), "批准重启服务", "服务重启已批准", "服务重启已启动"),
  r(p => (p.includes("/environments/") || p.includes("/incidents/")) && p.endsWith("/restarts"), "申请重启服务", "重启申请已提交", "服务重启申请已受理"),
  r(p => p.includes("/incidents/") && p.endsWith("/actions"), "提交故障处置动作", "故障处置已生效"),
  r(p => p.includes("/incidents/") && p.endsWith("/repair/quick-start"), "发起故障自动修复", "故障修复任务已启动", "故障修复任务已启动"),
  r(p => p.includes("/incidents/") && p.endsWith("/repair"), "创建故障修复任务", "故障修复任务已创建"),
  r(p => p.includes("/incidents/") && p.endsWith("/investigation"), "发起故障调查", "故障调查已启动", "故障调查已受理"),
  r(p => p.includes("/incidents/") && p.endsWith("/priority"), "批准优先排队修复", "已批准优先排队修复"),
  r(p => p.includes("/incidents/") && p.includes("/budgets"), "处理故障应急预算", "应急预算已处理"),
  r(p => p.includes("/incidents/"), "处理线上故障", "故障处理已生效"),

  // 模型配置
  r(p => p.includes("/model-configs/") && p.endsWith("/delete"), "删除模型配置", "模型配置已删除"),
  r(p => p.endsWith("/model-configs/default"), "设置默认模型配置", "默认模型配置已更新"),
  r(p => p.includes("/model-configs"), "保存模型配置", "模型配置已保存"),
];

function matchRule(route?: string | null, method = "POST"): RouteRule | null {
  if (!route) return null;
  const path = route.split("?")[0];
  const normalizedMethod = method.toUpperCase();
  for (const rule of ROUTE_RULES) {
    if (rule.test(path, normalizedMethod)) return rule;
  }
  return null;
}

export function describeRouteAction(route?: string | null, method = "POST"): string {
  return matchRule(route, method)?.action ?? "执行操作";
}

export function describeRouteResult(route: string | null | undefined, status: number, method = "POST"): string {
  const matched = matchRule(route, method);
  const action = matched?.action ?? "操作";
  if (status >= 400) {
    return action === "操作" ? "操作未通过" : `${action}未通过`;
  }
  if (status === 202) {
    if (matched?.accepted) return matched.accepted;
    return action === "操作" ? "操作已受理" : `${action}已受理`;
  }
  if (matched?.completed) return matched.completed;
  return action === "操作" ? "操作已完成" : `${action}已完成`;
}
