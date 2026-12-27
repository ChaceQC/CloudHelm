interface RouteRule {
  test: (route: string, method: string) => boolean;
  action: string;
}

const ROUTE_RULES: RouteRule[] = [
  // 项目与权限
  { test: (r, m) => r === "/api/projects" && m === "POST", action: "创建项目" },
  { test: (r, m) => /^\/api\/projects\/[^/]+$/.test(r) && m === "PATCH", action: "更新项目信息" },
  { test: r => r.endsWith("/automation-settings"), action: "保存自动化设置" },
  { test: r => r.includes("/members") || r.includes("/role-bindings"), action: "更新项目成员权限" },
  { test: r => r.includes("/repositories/") && r.endsWith("/fetches"), action: "同步远端代码" },
  { test: r => r.includes("/repositories/") && r.endsWith("/pushes"), action: "推送代码到远端" },
  { test: r => r.includes("/repositories/") && r.endsWith("/push-config"), action: "保存远端推送配置" },
  { test: r => r.endsWith("/repositories"), action: "登记代码仓库" },
  { test: r => r.endsWith("/deployment-analyses"), action: "部署分析" },
  { test: r => r.includes("/deployment-analyses/") && r.endsWith("/cancel"), action: "取消部署分析" },
  { test: r => r.endsWith("/adoptions"), action: "采纳部署配置建议" },
  { test: r => r.endsWith("/deployment-requirements"), action: "读取部署要求清单" },

  // 任务与协作
  { test: r => r.endsWith("/project-tasks"), action: "创建研发任务" },
  { test: r => r.includes("/tasks/") && r.endsWith("/cancel"), action: "取消研发任务" },
  { test: r => r.includes("/tasks/") && r.endsWith("/delete"), action: "删除研发任务" },
  { test: r => r.includes("/tasks/") && r.endsWith("/complete"), action: "完成研发任务" },
  { test: r => r.includes("/tasks/") && r.endsWith("/requirement-revisions"), action: "提交需求变更" },
  { test: r => r.includes("/tasks/") && r.endsWith("/work-plan/transfer"), action: "转交可写范围" },
  { test: r => r.includes("/tasks/") && r.endsWith("/work-plan/consolidate"), action: "合并分工交给一人继续" },
  { test: r => r.includes("/tasks/") && r.includes("/work-plan"), action: "保存开发分工" },
  { test: r => r.includes("/tasks/") && r.endsWith("/compositions"), action: "提交代码组合联调" },
  { test: r => r.includes("/tasks/") && r.includes("/interface-proposals/") && r.endsWith("/resolve"), action: "处理接口变更提案" },
  { test: r => r.includes("/work-items/") && r.endsWith("/accept"), action: "接受工作项结果" },
  { test: r => r.includes("/tasks/") && r.endsWith("/rework"), action: "提交返工修复" },
  { test: r => r.includes("/rework-issues/") && r.endsWith("/close"), action: "关闭返工问题" },

  // Agent 会话与推进
  { test: r => r.includes("/agent-sessions/") && r.endsWith("/delete"), action: "删除 Agent 会话" },
  { test: r => r.includes("/agent-sessions/") && r.endsWith("/reply"), action: "发送人工回复" },
  { test: r => r.includes("/agent-sessions/") && r.endsWith("/runs"), action: "推进 Agent 会话" },
  { test: r => r.includes("/agent-sessions"), action: "启动 Agent 会话" },
  { test: r => r.includes("/agent-runs/") && r.endsWith("/cancel"), action: "停止当前 Agent 执行" },
  { test: r => r.includes("/agent-runs"), action: "推进 Agent 执行" },
  { test: r => r.includes("/budget"), action: "更新预算额度" },

  // 工作区、预览与人测
  { test: r => r.includes("/workspaces/") && r.endsWith("/handoff"), action: "人工接管工作区" },
  { test: r => r.includes("/workspaces/") && r.endsWith("/return"), action: "交还工作区给 Agent" },
  { test: r => r.includes("/workspaces/") && r.endsWith("/files"), action: "保存工作区文件" },
  { test: r => r.includes("/development-environments") && r.endsWith("/pause"), action: "暂停开发环境" },
  { test: r => r.includes("/development-environments") && r.endsWith("/resume"), action: "恢复开发环境" },
  { test: r => r.includes("/development-environments") && r.endsWith("/reset"), action: "重置开发环境数据" },
  { test: r => r.includes("/development-environments") && r.endsWith("/dispose"), action: "销毁开发环境" },
  { test: r => r.includes("/development-environments"), action: "操作托管开发环境" },
  { test: r => r.endsWith("/candidate-previews") || r.endsWith("/development-previews"), action: "启动应用预览" },
  { test: r => r.includes("/preview-environments/") && r.endsWith("/stop"), action: "停止应用预览" },
  { test: r => r.includes("/preview-environments/") && r.endsWith("/revoke"), action: "撤销预览访问权限" },
  { test: r => r.includes("/human-tests") && r.endsWith("/conclude"), action: "提交人工测试结论" },
  { test: r => r.includes("/human-tests") && r.endsWith("/cancel"), action: "取消本轮人工测试" },
  { test: r => r.includes("/human-tests") && r.endsWith("/yield"), action: "让出人测环境资源" },
  { test: r => r.includes("/human-tests"), action: "发起人工测试" },
  { test: r => r.includes("/verifications"), action: "发起正式验收" },

  // 合并队列与 GitHub Actions
  { test: r => r.includes("/merge-queue/") && r.endsWith("/reviews"), action: "提交合并审查结论" },
  { test: r => r.includes("/merge-queue/") && r.endsWith("/execute"), action: "执行合入主分支" },
  { test: r => r.includes("/merge-queue/") && r.endsWith("/withdraw"), action: "撤回合并请求" },
  { test: r => r.includes("/merge-queue"), action: "加入合并队列" },
  { test: r => r.includes("/github-actions/link"), action: "关联 GitHub Actions" },
  { test: r => r.includes("/github-actions/dispatch"), action: "触发 GitHub Actions" },
  { test: r => r.includes("/github-actions/") && r.endsWith("/refresh"), action: "刷新 GitHub Actions 状态" },

  // 发布、部署计划与环境
  { test: r => r.endsWith("/prepare-deployment"), action: "准备部署计划" },
  { test: r => r.includes("/deployment-plans/") && r.endsWith("/approvals"), action: "批准部署计划" },
  { test: r => r.includes("/deployment-plans/") && r.endsWith("/readiness"), action: "检查部署前置条件" },
  { test: r => r.includes("/deployment-plans/") && r.endsWith("/cancel"), action: "申请停止部署" },
  { test: r => r.includes("/deployment-plans/") && r.endsWith("/closeout"), action: "核对停止部署结果" },
  { test: r => r.includes("/deployment-plans/") && r.endsWith("/rework"), action: "提交部署返工" },
  { test: r => r.endsWith("/deployment-plans"), action: "生成部署计划" },
  { test: r => r.endsWith("/rollbacks"), action: "触发版本回滚" },
  { test: r => r.endsWith("/builds"), action: "发起镜像构建" },
  { test: r => r.includes("/source-acceptances/") && r.endsWith("/revoke"), action: "撤销源码验收记录" },
  { test: r => r.endsWith("/source-acceptances"), action: "登记源码验收结果" },
  { test: r => r.includes("/release-validations/") && r.endsWith("/revoke"), action: "撤销发布验证" },
  { test: r => r.endsWith("/release-validations"), action: "发起发布验证" },
  { test: r => r.includes("/releases/") && r.endsWith("/revoke"), action: "撤销发布版本" },
  { test: r => r.endsWith("/releases"), action: "创建发布版本" },
  { test: r => r.endsWith("/deliveries"), action: "发起自动交付" },
  { test: r => r.endsWith("/configurations"), action: "保存环境运行配置" },
  { test: r => r.endsWith("/preauthorization"), action: "更新环境预授权" },
  { test: r => r.includes("/secrets/") && r.endsWith("/revoke"), action: "撤销环境密钥" },
  { test: r => r.endsWith("/secrets"), action: "登记环境密钥" },
  { test: r => r.endsWith("/config-files"), action: "上传环境配置文件" },
  { test: r => r.includes("/backups/") && r.endsWith("/approve"), action: "批准数据备份" },
  { test: r => r.includes("/backups/") && r.endsWith("/delete"), action: "删除数据备份" },
  { test: r => r.includes("/backups/") && r.endsWith("/restore"), action: "发起数据还原" },
  { test: r => r.includes("/restores/") && r.endsWith("/approve"), action: "批准数据还原" },
  { test: r => r.endsWith("/backups"), action: "发起数据备份" },
  { test: r => r.includes("/probes/") && r.endsWith("/delete"), action: "删除健康探针" },
  { test: r => r.includes("/probes"), action: "保存健康探针配置" },
  { test: r => r.includes("/notification-channels/") && r.endsWith("/delete"), action: "删除告警渠道" },
  { test: r => r.includes("/notification-channels/") && r.endsWith("/test"), action: "发送测试通知" },
  { test: r => r.includes("/notification-channels"), action: "保存告警渠道" },
  { test: r => r.includes("/notification-policy") || r.includes("/notifications/policy"), action: "保存告警通知策略" },
  { test: r => r.endsWith("/environments"), action: "绑定部署环境" },
  { test: r => r.includes("/registry-credentials"), action: "管理镜像仓库凭据" },
  { test: r => r.includes("/remote-targets") || r.includes("/targets/"), action: "管理远端节点" },
  { test: r => r.includes("/maintenance") || r.includes("/emergency"), action: "处理本机应急状态" },

  // 故障与运维
  { test: r => r.includes("/restarts/quick-approve"), action: "批准重启服务" },
  { test: r => r.includes("/restarts/") && r.endsWith("/approve"), action: "批准重启服务" },
  { test: r => (r.includes("/environments/") || r.includes("/incidents/")) && r.endsWith("/restarts"), action: "申请重启服务" },
  { test: r => r.includes("/incidents/") && r.endsWith("/actions"), action: "提交故障处置动作" },
  { test: r => r.includes("/incidents/") && r.endsWith("/responses"), action: "查询故障处置记录" },
  { test: r => r.includes("/incidents/") && r.endsWith("/repairs"), action: "查询故障修复列表" },
  { test: r => r.includes("/incidents/") && r.endsWith("/repair"), action: "创建故障修复任务" },
  { test: r => r.includes("/incidents/") && r.endsWith("/repair/quick-start"), action: "创建并启动故障修复任务" },
  { test: r => r.includes("/incidents/") && r.endsWith("/investigation"), action: "故障调查" },
  { test: r => r.includes("/incidents/") && r.endsWith("/priority"), action: "批准修复任务优先排队" },
  { test: r => r.includes("/incidents/") && r.includes("/budgets"), action: "处理故障应急预算" },
  { test: r => r.includes("/incidents/"), action: "处理故障" },

  // 模型配置
  { test: r => r.includes("/model-configs/") && r.endsWith("/delete"), action: "删除模型配置" },
  { test: r => r.includes("/model-configs"), action: "保存模型配置" },
];

export function describeRouteAction(route?: string | null, method = "POST"): string {
  if (!route) return "操作";
  const path = route.split("?")[0];
  for (const rule of ROUTE_RULES) {
    if (rule.test(path, method)) return rule.action;
  }
  return "提交操作";
}

export function describeRouteResult(route: string | null | undefined, status: number, method = "POST"): string {
  const action = describeRouteAction(route, method);
  if (status >= 400) return `${action}未通过`;
  if (status === 202) return `已提交${action}`;
  return `已完成${action}`;
}
