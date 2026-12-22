# 桌面端全自动流程缺陷修复与收尾执行步骤

日期：2026-12-22
基准分支：`dev`（基于提交 `5f18994` 及其工作区改动）
关联计划：[桌面端与后台全自动流程改造计划](desktop-automation-plan.md)

本文整理自第四阶段联调前对当前 `dev` 分支代码的逐项核查，列出需要修复的功能缺陷、历史演练脚本适配项、文档遗漏和实机验收步骤。整体架构保持不变，按下面四个批次顺序推进，每完成一批运行对应的定向检查，确认通过再进入下一批。

| 批次 | 处理范围 | 完成标志 |
| --- | --- | --- |
| 第一批 | 影响正常交付和状态判断的 6 项缺陷 | L3 自动预检可用、暂停与人工交还后能继续推进、Release 和线上应用匹配准确、异常停止不再误报 |
| 第二批 | 8 项交互、权限校验和页面展示问题 | 按钮可用性与后端权限一致、人工测试打回自动返工、审批卡片能看到具体改动并可跳差异、环境异常状态可见 |
| 第三批 | 历史演练脚本修复与演示手册修正 | P4/P5 演练脚本不再与后台自动推进冲突或报错，演示文档操作顺序与访问前提准确 |
| 第四批 | 最小范围补充验证与 Windows 原生实测 | 补齐自动验证缺口，在 Windows Tauri 原生窗口跑通首次全自动交付与第二次版本升级 |

---

## 执行前约定

- **环境分工**：后端代码改动、数据库检查、契约校验和 Python 自动化脚本在 WSL Ubuntu 中执行；Desktop 前端构建、类型检查和原生窗口实测直接在 Windows 上执行。
- **事务与入队顺序**：在业务命令中补发 `enqueue_autopilot()` 时，必须放在 `save_result()` 或 `persist_result()` 之后、同一个数据库事务提交之前，否则 `enqueue_autopilot()` 查询 `source_command_id` 会因命令记录尚未落库而失败。
- **协议同步**：只要修改了 `packages/contracts/` 下的字段（如第二批的 `InboxPendingApproval`），必须重新导出 [hub-openapi.json](../../packages/contracts/p1/hub-openapi.json)，同步生成 [agent-contract.generated.ts](../../apps/desktop/src/agent-contract.generated.ts)，并运行 `scripts.p1.check_public_contracts`。

---

## 第一批：修复阻断主流程与状态失真问题

### 1.1 给 Hub Worker 补齐 L3 自动预检配置

**原因**：自动生成部署计划和执行 L3 预检由 Hub Worker 触发，预检函数 `inspect_delivery()` 依赖 `CLOUDHELM_REMOTE_PORT`、`CLOUDHELM_REMOTE_CA_FILE` 和 `CLOUDHELM_REMOTE_ARTIFACT_ROOT` 三个环境变量。当前 [cloudhelm_stack.py](../../scripts/cloudhelm_stack.py) 只在启动 `hub-api` 时设置了这三项，启动 `hub-worker` 时没有传入，且 `_clean_env()` 会清空进程继承的 `CLOUDHELM_*` 变量。按 `demo-full` 方式启动 L3 后，Worker 自动预检会因为找不到 HTTPS 通道和归档目录而失败，导致首页「批准部署」按钮被禁用。

**涉及文件**：
- [scripts/cloudhelm_stack.py](../../scripts/cloudhelm_stack.py)
- [modules/delivery/deployment_readiness.py](../../modules/delivery/deployment_readiness.py)（只读核对，无需改业务逻辑）

**修改步骤**：
1. 在 `scripts/cloudhelm_stack.py` 的 `_start_hub()` 中，当 `tls_info` 不为空（`cfg.profile == "L3"`）时，把以下三个配置同时写入 `common_runtime_env` 或 `worker_env`（与 `api_env` 保持完全一致）：
   - `CLOUDHELM_REMOTE_CA_FILE = str(tls_info["ca_cert"])`
   - `CLOUDHELM_REMOTE_ARTIFACT_ROOT = str(cfg.artifact_dir)`
   - `CLOUDHELM_REMOTE_PORT = str(cfg.remote_port)`
2. 检查 `_start_hub()` 中 L3 服务的启动顺序：第 6 步远端 HTTPS 通道进程仅依赖数据库和 `tls_info`，不依赖 `hub-worker` 或 `hub-api` 先启动。在 L3 模式下，将远端 HTTPS 通道调整到 `hub-worker` 之前启动并等待端口就绪，避免重启实例时 Worker 刚上线就消费历史 `release.prepare_deployments` 作业，撞上远端 HTTPS 端口尚未监听而误判预检失败。
3. 检查 `scripts/p4_desktop.py`、`scripts/p5_desktop.py` 等其他本地栈启动入口，确认没有遗漏向 Worker 透传这三个变量。

**定向验证**：
- 在 WSL 启动临时 L3 实例或真实 `serve_https` + `ArtifactStore`，**不替换** `inspect_delivery()`，让 Worker 真实执行一次 `release.prepare_deployments`，确认落库的 `DeploymentReadiness` 中 `https` 与 `archive` 检查项全部通过，且 `/api/projects/{project_id}/inbox` 返回 `readiness_ready: true`。

---

### 1.2 任务暂停恢复后重新安排自动推进

**原因**：任务处于 `paused` 期间，队列中已经排队的 `autopilot_jobs` 会被 Worker 消费并记为 `state="skipped", reason_code="task_paused"`。调用恢复接口时，[control_commands.py](../../modules/collaboration/control_commands.py) 的 `set_task_paused()` 仅调用 `resume_task_waits_in_uow()` 唤醒未关闭的工具或回复等待；如果暂停时没有挂起的等待项，任务切回 `active` 后后台不会再派发任何步骤，界面会一直停在“正在开发”。

**涉及文件**：
- [modules/workflow/autopilot.py](../../modules/workflow/autopilot.py)
- [modules/collaboration/application.py](../../modules/collaboration/application.py)
- [modules/agent_runtime/autopilot_handlers.py](../../modules/agent_runtime/autopilot_handlers.py)
- [modules/integration/autopilot_handlers.py](../../modules/integration/autopilot_handlers.py)

**修改步骤**：
1. 在 `modules/workflow/autopilot.py` 的 `AUTOPILOT_ACTIONS` 中新增恢复推进动作 `task.resume_progress`，规则为 `AutopilotActionRule("task", ("task.command", "resource.read"))`。
2. 在 `modules/collaboration/application.py` 的 `TaskApplication._execute()` 中，紧接 `persist_result(context, result, status)` 之后（仿照 `CompleteTaskRequest` 的入队位置），当满足以下条件时在同一数据库事务中入队 `task.resume_progress`：
   - `isinstance(request, ResumeTaskRequest)` 且 `status == 200` 且 `result.outcome == "resumed"`；
   - `self.dbos_client is not None` 且 `not context.task["is_internal"]`；
   - 幂等键使用 `f"auto-resume-{context.task['task_id']}-{context.envelope.command_id}"`。
3. 在 `modules/agent_runtime/autopilot_handlers.py` 实现并注册 `handle_resume_progress(ctx)`，按当前数据库实时状态决定下一步动作（不依赖旧的被跳过作业）：
   - 先核对 `_task_is_current()`、无活跃接管、无活跃 Run（`agent_runs.state in ('queued', 'running')`）、无未关闭的 `agent_operation_waits`、无进行中的工作区操作；若已有在途执行，直接返回 `skipped("task_progress_already_active")`。
   - 若已存在未撤回的 `merge_queue` 记录：
     - `state == "merged"` 时转交 `_complete_after_merge()`；
     - `state == "awaiting_evidence"` 时核对最新 `final_check`：已通过且可用则转交 `trigger_auto_merge_after_final_check()`，已失败则按自动返工逻辑处理，无在途检查则调用 `_dispose_or_start_final_check()`；
     - `state == "conflict"` 时触发合并冲突自动返工。
   - 若仍是未分工的单个初始工作项且处于 `ready`、尚无会话，转交 `handle_start_initial()`；若协调 Agent 已产出 `agent_plan_ready` 但分工未保存，转交 `_handle_coordinator_plan()`。
   - 若为多 Agent 分工：
     - 找出所有 `state == "ready"`、无活跃 Run、无开放等待的非集成开发工作项，**同时涵盖尚未建会话的新项和已有 `idle` 会话的旧项**（修正 `_ready_dev_targets()` 在 `require_depends_on=False` 时跳过已有 `owner_session_id` 的限制），按续跑上限逐一启动；
     - 若所有非集成开发项均已 `submitted`/`accepted`，转交 `_handle_multi_candidate_ready()` 完成组合或入队合并。
   - 若为单开发模式：
     - 工作项已 `submitted` 且有最新候选未入队时，调用 `_enqueue_candidate()`；
     - 工作项为 `ready`/`running` 且会话处于 `idle` 时，检查 `_consecutive_auto_continue_rounds()` 未超限后通过 `_start_work_item_run()` 启动续跑 Run。

**定向验证**：
- 模拟任务创建后立即暂停、确认原有 `task.start_initial` 已被 Worker 消费并记为 `skipped(task_paused)`，随后调用 `POST /api/tasks/{task_id}/resume`，验证新入队的 `task.resume_progress` 成功启动开发会话并最终自动完成整个任务。
- 模拟开发一轮结束后中途暂停（跳过续跑或入队合并）、再恢复，验证不会重复开第二个活跃 Run，且能接续进入后续阶段。

---

### 1.3 工作区人工交还确认后自动继续，解除与暂停状态的互锁

**原因**：存在两处衔接问题。第一，[handoff_input.py](../../modules/workspaces/handoff_input.py) 的 `confirm_handoff_input()` 完成输入确认后没有入队任何后续步骤，而被交还重置为 `ready` 的开发工作项不会自动启动新一轮会话。第二，当任务先暂停、工作区随后交还时形成互锁：恢复任务要求 `input_status == "valid"`，而确认交还输入在后端 [handoff_input.py:109](../../modules/workspaces/handoff_input.py) 和前端 [WorkspaceControlDrawer.tsx:105-113](../../apps/desktop/src/components/WorkspaceControlDrawer.tsx) 都只允许 `draft`/`active` 状态，拒绝 `paused` 状态，导致两个操作都点不动。

**涉及文件**：
- [modules/workspaces/handoff_input.py](../../modules/workspaces/handoff_input.py)
- [modules/workspaces/handoffs.py](../../modules/workspaces/handoffs.py)
- [services/hub-api/runtime.py](../../services/hub-api/runtime.py)
- [apps/desktop/src/components/WorkspaceControlDrawer.tsx](../../apps/desktop/src/components/WorkspaceControlDrawer.tsx)
- [apps/desktop/src/components/InboxActionCard.tsx](../../apps/desktop/src/components/InboxActionCard.tsx)

**修改步骤**：
1. 解除后端互锁：将 `modules/workspaces/handoff_input.py` 第 109 行的状态校验从 `{"draft", "active"}` 放宽为 `{"draft", "active", "paused"}`。确认输入后仅推进 `input_validity_revision` 并将 `input_status` 置为 `valid`，不擅自把 `paused` 任务改成 `active`。
2. 给 `WorkspaceHandoffApplication.__init__`（`modules/workspaces/handoffs.py`）增加可选参数 `client=None`，在 `services/hub-api/runtime.py` 初始化 `handoffs` 时传入 `client=client`，并在 `confirm_input()` 中透传给 `confirm_handoff_input(..., client=self.client)`。
3. 在 `confirm_handoff_input()` 执行完 `save_result()` 和 `append_event("task.handoff_input_confirmed")` 之后、退出 `UnitOfWork` 之前，若 `client is not None` 且 `context.task["state"] == "active"` 且 `not context.task["is_internal"]`，入队 `task.resume_progress`（幂等键 `f"auto-handoff-confirmed-{handoff_id}-{command.command_id}"`）。如果任务当时是 `paused`，不入队，等用户随后点“恢复任务”再由 1.2 的逻辑接管。
4. 解除前端互锁：在 `apps/desktop/src/components/WorkspaceControlDrawer.tsx` 中，拆分 `taskBlocked` 与确认输入的状态校验：`takeoverDisabled` 仍要求 `active`/`draft`，但 `confirmDisabled` 允许 `task.state` 为 `active`、`draft` 或 `paused`（仍需满足未取消、未关闭普通推进、且为交还人本人）。
5. 在 `apps/desktop/src/components/InboxActionCard.tsx` 中，当任务处于 `paused` 且 `task.input_status !== "valid"` 时，将「恢复任务」按钮禁用并提示“请先在工作区确认人工交还的输入，再恢复任务”，避免用户点恢复直接报错。

**定向验证**：
- 场景 A（运行中接管交还）：任务运行中接管工作区 → 修改文件并交还 → 调用 `confirm-input` → 验证 `task.resume_progress` 自动唤醒被重置为 `ready` 的开发会话并跑完后续合入。
- 场景 B（暂停叠加交还）：任务暂停 → 交还工作区（`input_status="needs_review"`） → 在 `paused` 状态下先调 `confirm-input` 成功（任务保持 `paused` 且 `input_status="valid"`） → 再调用 `resume` 成功并继续推进。

---

### 1.4 修正最新 Release 的排序与默认选择

**原因**：[snapshot.py](../../modules/sync/snapshot.py) 构建 `SyncObject` 时没有为 `release` 填入版本序号，`SyncObject.revision` 默认全为 `0`，且查询按 `release_id`（摘要字符串）排序。前端 [DeployHubPanel.tsx](../../apps/desktop/src/DeployHubPanel.tsx) 和 [CreatePlanModal.tsx](../../apps/desktop/src/components/CreatePlanModal.tsx) 按 `b.revision - a.revision` 取第一项作为最新 Release，实际变成了按随机摘要排序，多版本下会选错旧版。

**涉及文件**：
- [modules/sync/snapshot.py](../../modules/sync/snapshot.py)
- [apps/desktop/src/DeployHubPanel.tsx](../../apps/desktop/src/DeployHubPanel.tsx)
- [apps/desktop/src/components/CreatePlanModal.tsx](../../apps/desktop/src/components/CreatePlanModal.tsx)

**修改步骤**：
1. 在 `modules/sync/snapshot.py` 的 `delivery_objects()` 中，将 `releases` 和 `deployment_plans` 的查询排序改为按 `created_at.desc(), <主键>.desc()`，不再按哈希 ID 升序返回。同时为 `release` 按项目内创建时间顺序计算 1 起的展示序号或直接依赖时间倒序，避免全为 `0`。
2. 在 `apps/desktop/src/DeployHubPanel.tsx` 中，调用后端已经存在的按创建时间倒序接口 `GET /api/projects/${projectId}/releases`（随 `snapshot?.captured_at` 刷新），直接使用服务端返回顺序作为 Release 列表，取第 0 项作为 `latestReleaseId`。版本列表里去掉无意义的 `r0` 标记，改为展示 Release 短 ID、源提交短号（`source_commit.slice(0, 8)`）和对应任务短 ID。
3. 在 `apps/desktop/src/components/CreatePlanModal.tsx` 中，改为从 `GET /api/projects/${projectId}/releases`（或由 `DeployHubPanel` 透传、打开弹窗时查询）获取按创建时间倒序排列的 Release 列表，默认选中第 0 项，并在下拉选项中显示提交短号，方便用户核对目标版本。注意当异步列表加载完成且用户尚未手动改选时，将 `releaseId` 同步为最新第一项。

**定向验证**：
- 同一项目连续产出 2 个以上 Release（人为保证第二个 Release 的哈希 ID 字典序小于第一个），核对 `/api/projects/{project_id}/releases`、首页「发布与环境」的「最新可用 Release」以及「部署其他版本」弹窗默认选中项均指向最新创建的 Release。

---

### 1.5 按当前环境修订匹配正在运行的部署计划

**原因**：[EnvironmentDeployCard.tsx:70](../../apps/desktop/src/components/EnvironmentDeployCard.tsx) 使用 `envPlans.find(p => p.status === "succeeded")` 查找线上计划。由于历史成功部署的状态会保持为 `succeeded`，升级过多次后可能匹配到旧计划，进而被 [DeployedApp.tsx:26](../../apps/desktop/src/components/DeployedApp.tsx) 的 `deployment.execution_revision !== revision` 拦截，导致明明部署成功却无法打开应用。

**涉及文件**：
- [modules/sync/snapshot.py](../../modules/sync/snapshot.py)
- [apps/desktop/src/components/EnvironmentDeployCard.tsx](../../apps/desktop/src/components/EnvironmentDeployCard.tsx)

**修改步骤**：
1. 在 `modules/sync/snapshot.py` 的 `delivery_objects()` 处理 `kind == "plan"` 时，关联查询 `environment_revisions` 表，将该部署计划对应的 `environment_revision`（执行修订号，尚未登记执行时保持 `0`）写入 `SyncObject.revision` 字段（无需改动 `SyncObject` 契约结构）。
2. 在 `apps/desktop/src/components/EnvironmentDeployCard.tsx` 中，获取当前环境修订号 `currentEnvRevision = envDetail?.environment_revision ?? envObj.revision`，将 `succeededPlan` 的筛选条件修改为：
   ```tsx
   const succeededPlan = currentEnvRevision > 0
     ? envPlans.find(p => p.status === "succeeded" && p.revision === currentEnvRevision)
     : undefined;
   ```
3. 在渲染 `<DeployedApp>` 前增加一致性保护：仅当 `liveDeployment && liveDeployment.status === "succeeded" && liveDeployment.execution_revision === liveDeployment.environment_revision` 时作为当前线上应用入口展示；若 `succeededPlan` 切换，及时清空旧的 `liveDeployment` 状态，防止切换瞬间残留旧计划按钮。

**定向验证**：
- 对同一环境完成首次部署（r1）和第二次升级部署（r2），确认两次计划状态均为 `succeeded`，且 r2 计划 ID 字典序大于或小于 r1 时，环境卡片均准确选中 `revision === 2` 的计划，`<DeployedApp>` 按钮处于可用状态且打开的是当前版本。

---

### 1.6 修正合入结果不明和发布步骤跳过时的阶段展示

**原因**：两类异常停止在状态推导中被当成正常推进或已完成。第一，[merge_execution.py:177](../../modules/integration/merge_execution.py) 在 Git 合入结果为 `unknown`（以及 `prepare` 结果为 `unknown`）时直接返回，未在数据库留痕，[task_stage.py:402](../../modules/collaboration/task_stage.py) 看到 `entry.state == "applying"` 就一直显示 `merging`，用户收不到核对待办。第二，[task_stage.py:335](../../modules/collaboration/task_stage.py) 判断发布阶段失败时只查 `autopilot_jobs.state == "failed"`，但权限失效、无法找到项目级发起人或业务拒绝等都会记成 `state == "skipped"`，导致没生成 Release 却进入 `done`，[TaskAutoSummary.tsx:365](../../apps/desktop/src/components/TaskAutoSummary.tsx) 直接提示“已完成发布打包”。

**涉及文件**：
- [modules/integration/merge_execution.py](../../modules/integration/merge_execution.py)
- [modules/collaboration/task_stage.py](../../modules/collaboration/task_stage.py)
- [apps/desktop/src/components/TaskAutoSummary.tsx](../../apps/desktop/src/components/TaskAutoSummary.tsx)

**修改步骤**：
1. 在 `modules/integration/merge_execution.py` 中，不新增未评审的 `merge_queue.state` 枚举（保持 `applying` / `preparing` 以维持原有 `reconcile` 入口和队列互斥锁），但在 `prepare` 和 `_finish_apply` 遇到 `outcome == "unknown"` 时，在事务中向 `event_log` 写入对应的未确认事件（如 `integration.apply_unknown` / `integration.prepare_unknown`，`aggregate_kind="integration"`, `aggregate_id=entry.entry_id`, `payload` 包含 `attempt_id`、`phase`、`reason_code`）。后续核对成功并写入 `integration.merged` / `integration.withdrawn` / `integration.baseline_changed` / `integration.prepared` 时自然覆写最新状态。
2. 在 `modules/collaboration/task_stage.py` 的 `_merge_stage()` 中，当 `entry.state in {"applying", "preparing"}` 时，检查 `event_log` 中该 `entry.entry_id` 最新事件是否为当前 `attempt_id` 的 `*_unknown` 事件；若是，返回 `("needs_attention", TaskAttention(kind="operation_unknown", code="merge_operation_unknown", summary="合并队列执行结果尚未确认，后台已停止自动推进。", next_action="请到合并队列核对原操作结果，确认后再决定下一步。"))`。
3. 在 `modules/collaboration/task_stage.py` 的 `_completed_stage()` 中调整完成态判断顺序：
   - 先查询 `releases` 表是否存在该任务对应的记录（`releases.c.value_json["task_id"].astext == task["task_id"]`）；若已存在，直接返回 `("done", None)`。
   - 若尚未生成 Release，再依次检查 `release_check` 的在途/失败/`unknown` 状态和排队中的 `task.after_completed`/`task.after_release_check` 作业。
   - 接着查询当前 `control_revision` 下最新一条已结束的 `task.after_completed` 或 `task.after_release_check` 作业（同时覆盖 `failed` 和 `skipped`）：
     - 若状态为 `failed`，返回 `needs_attention`；
     - 若状态为 `skipped`，排除本就无需打包的正常跳过（`merged_verification_report_missing`、`release_already_created`），其余如 `permission_denied`、`permission_revision_changed`、`project_actor_unavailable`、各类 `release_*` 业务拒绝，均返回 `("needs_attention", TaskAttention(kind="blocked", code=reason, summary="任务已完成，但自动打包 Release 未执行，后台已停止后续准备。", next_action="核对发起人权限与发布条件后，手动完成发布打包。"))`。
4. 在 `apps/desktop/src/components/TaskAutoSummary.tsx` 中，检查 `hub.snapshot`（或任务关联的 Release 状态）是否存在对应 Release：只有确认已存在 Release 时才提示“代码已合入主线并完成发布打包”；若任务已 `completed` 且 `stage === "done"` 但无对应 Release（例如不走发布打包的任务），仅提示“研发任务已完成”。

**定向验证**：
- 模拟 `store.apply()` 返回 `"unknown"`，检查 `TaskView.stage` 变为 `needs_attention`（`kind == "operation_unknown"`）并出现在 `/inbox` 的 `task_attentions`；模拟随后核对确认合入，确认告警消失。
- 模拟任务完成后 `task.after_completed` 因发起人权限被撤销记为 `skipped(permission_denied)` 且无 Release，检查 `TaskView.stage` 为 `needs_attention` 而非 `done`，且桌面端不出现“已完成发布打包”提示。

---

## 第二批：补齐操作交互、权限校验与展示细节

### 2.1 故障进入观察期后禁用快捷重启按钮

**原因**：后端 [restart.py:29](../../modules/operations/restart.py) 和 [restart.py:157](../../modules/operations/restart.py) 只允许 `investigating` 状态的故障发起重启，但 [inbox_queries.py:368](../../modules/sync/inbox_queries.py) 和 [ProjectIncidents.tsx:167](../../apps/desktop/src/components/ProjectIncidents.tsx) 对 `observing` 状态也开放了重启按钮，用户点击后确定返回 `409 restart_incident_changed`。

**涉及文件**：
- [modules/sync/inbox_queries.py](../../modules/sync/inbox_queries.py)
- [apps/desktop/src/components/ProjectIncidents.tsx](../../apps/desktop/src/components/ProjectIncidents.tsx)
- [apps/desktop/src/components/InboxActionCard.tsx](../../apps/desktop/src/components/InboxActionCard.tsx)

**修改步骤**：
1. 在 `modules/sync/inbox_queries.py` 的 `_collect_incident_actions()` 中，将 `can_quick_restart` 改为 `bool(item.status == "investigating" and can_restart_perm and release_id)`；`can_quick_repair` 保持允许 `investigating` 与 `observing`。
2. 在 `apps/desktop/src/components/ProjectIncidents.tsx` 中，将 `canQuickRestart` 的状态条件收窄为 `incident.status === "investigating"`，并在 `incident.status === "observing"` 时给出明确的禁用提示“服务已恢复并进入观察期，当前无需重启后端”。
3. 在 `apps/desktop/src/components/InboxActionCard.tsx` 中，同样为 `item.status === "observing"` 提供清晰的禁用原因文案，不再笼统提示缺少权限。

**定向验证**：
- 将故障置为 `observing` 后请求 `/inbox` 并打开「运维与故障」，确认「批准重启后端」按钮禁用且提示准确，「发起自动修复」仍按权限正常可用。

---

### 2.2 统一一键修复入口与后续自动验收的权限要求

**原因**：[repair.py:134-137](../../modules/operations/repair.py) 的 `_begin_quick()` 只校验 `incident.respond`、`task.command` 和 `incident.request`，但后续自动正式验收 [product_checks.py:105-106](../../modules/integration/product_checks.py) 强制要求 `project.manage` 和 `fact.archive`。若入口允许缺少后两项权限的用户提交，修复任务会先启动开发并消耗预算，最终卡在验收前。同时前端和收件箱判断里漏掉了 `incident.request` 和 `fact.archive`。

**涉及文件**：
- [modules/operations/repair.py](../../modules/operations/repair.py)
- [modules/sync/inbox_queries.py](../../modules/sync/inbox_queries.py)
- [apps/desktop/src/components/ProjectIncidents.tsx](../../apps/desktop/src/components/ProjectIncidents.tsx)
- [apps/desktop/src/components/InboxActionCard.tsx](../../apps/desktop/src/components/InboxActionCard.tsx)

**修改步骤**：
1. 将一键修复所需权限统一为：`incident.respond`、`incident.request`、`task.command`、`project.manage`、`fact.archive`。
2. 在 `modules/operations/repair.py` 的 `_begin_quick()` 补充 `delivery_context(uow, actor, project_id, "project.manage")` 和 `delivery_context(uow, actor, project_id, "fact.archive")` 校验。
3. 在 `modules/sync/inbox_queries.py` 的 `_collect_incident_actions()` 中，将 `can_repair_perm` 更新为 `{"incident.respond", "incident.request", "task.command", "project.manage", "fact.archive"} <= actions`。
4. 在 `apps/desktop/src/components/ProjectIncidents.tsx` 中同步校验这 5 项权限，并更新 `ProjectIncidents.tsx` 和 `InboxActionCard.tsx` 的禁用说明。

**定向验证**：
- 使用仅拥有 `developer` 或 `deployment_approver` 角色的账号检查 `/inbox` 和直接调用 `POST .../repair/quick-start`，确认均被拒绝（`can_quick_repair: false`、接口返回 `403`）；使用 `project_owner` 账号调用，确认正常通过并能跑完后续自动正式验收。

---

### 2.3 人工测试打回后自动唤醒返工并修正待办分类

**原因**：[human_tests.py:265-287](../../modules/integration/human_tests.py) 在测试人员提交 `changes_requested` 后，仅调用 `receive_feedback_in_uow()` 登记返工问题并将工作项改回 `ready`（或超限时标为 `blocked`），没有入队唤醒开发会话。同时，[task_stage.py:378](../../modules/collaboration/task_stage.py) 在 `entry.state == "merged"` 时优先匹配 `human_test_*` 阻塞项，导致打回后待办卡片依然显示“待人工测试”，而不是“正在返工”或“等待处理返工”。

**涉及文件**：
- [modules/integration/human_tests.py](../../modules/integration/human_tests.py)
- [modules/integration/autopilot_completion.py](../../modules/integration/autopilot_completion.py)
- [modules/collaboration/task_stage.py](../../modules/collaboration/task_stage.py)

**修改步骤**：
1. 在 `modules/integration/human_tests.py` 的 `conclude()` 中，当 `request.conclusion == "changes_requested"` 且 `task["state"] != "completed"` 且 `self.client is not None` 时，在同一事务（`save_result` 之后）中调用 `enqueue_after_human_test_in_uow()`，使用独立前缀的幂等键 `f"auto-human-test-rework-{session.session_id}-{command.command_id}"`。
2. 在 `modules/integration/autopilot_completion.py` 的 `handle_after_human_test()` 中识别 `auto-human-test-rework-` 前缀：
   - 查询对应的 `human_test_sessions` 记录和由 `receive_feedback_in_uow()` 生成的返工问题；
   - 若目标工作项已被标为 `blocked`（`blocked_reason == "rework_needs_decision"`），直接返回 `AutopilotOutcome("skipped", "auto_rework_limit_reached")` 交由人工介入；
   - 若目标工作项为 `ready`，调用 `trigger_auto_rework()`（传入人工测试反馈的 `summary`、`steps`、`expected`、`actual`，注意**不传**已合入的 `merge_entry`，不撤回历史已合入记录），按项目自动返工上限唤醒原开发会话修复问题。
3. 在 `modules/collaboration/task_stage.py` 的 `_merge_stage()` 与 `derive_task_stage()` 中修正 `entry.state == "merged"` 时的判断优先级：
   - 若存在活跃的开发/协调 Run 或排队中的返工/推进 autopilot 作业，优先返回 `developing` / `planning`，不再卡在 `human_test`；
   - 若存在工作项处于 `blocked`（如 `rework_needs_decision`）或 `blockers` 包含 `rework_unresolved`，优先返回返工相关的 `needs_attention`；
   - 只有在无活跃返工、所有必需工作项已接受/已提交且无未解决返工问题时，才因 `human_test_*` 阻塞项展示 `kind="human_test"` 待办。

**定向验证**：
- 在开启人工测试策略的任务中提交 `changes_requested` 结论，验证后台自动唤醒对应开发会话并传入测试反馈；同时验证期间 `TaskView.stage` 切回 `developing`（超返工上限时切为 `rework_limit`），不再在待办中错误显示“待人工测试”。

---

### 2.4 清理被后续进展覆盖的历史自动推进错误提示

**原因**：[task_stage.py:224-250](../../modules/collaboration/task_stage.py) 的 `_attention_from_autopilot()` 只查 `state in ('skipped', 'failed')` 的最新记录，忽略了之后已经成功的 `autopilot_jobs` 记录，并且在 `_merge_stage()` 调用点（第 485 行）传入了 `latest_run_created_at=None`。这会导致早期一次已恢复的失败或跳过记录，在后续推进中反复覆盖当前真实状态。

**涉及文件**：
- [modules/collaboration/task_stage.py](../../modules/collaboration/task_stage.py)

**修改步骤**：
1. 改造 `_attention_from_autopilot()` 的查询逻辑：改为读取当前 `(control_revision, input_validity_revision)` 下时间最新的一条已结束 `autopilot_jobs` 记录（状态包含 `succeeded`、`skipped`、`failed`）。
2. 如果最新一条已结束作业的状态是 `succeeded`，说明自动推进已经恢复，直接返回 `None`。
3. 如果最新一条是 `failed` 或阻断类 `skipped`，将它的 `finished_at` 与最近一次实际业务推进时间（取最新 `agent_runs.created_at`、最新 `merge_queue` 非撤回事件时间、最新 `product_check` 事件时间的最大值）比较；只要已有更新的业务推进，同样返回 `None`。
4. 在 `derive_task_stage()` 调用 `_merge_stage()` 处传入正确的最新业务推进时间，不再传 `None`。

**定向验证**：
- 构造一条先出现模型配置缺失或权限失败的 `autopilot_jobs` 记录、随后修复条件并成功执行新一轮 Run 或合并推进的场景，确认 `TaskView.attention` 立即清空，不残留旧报错。

---

### 2.5 准备部署计划时沿用合法的资源槽位设置

**原因**：[deployment_prepare.py:423-429](../../modules/delivery/deployment_prepare.py) 决定是否复用上一版环境配置的资源配额时，用了严格全等 `prev_config.resources == target.capacity`。按照 [deployment_control.py:76-81](../../modules/delivery/deployment_control.py) 的 `check_plan_resources()` 规则，`memory_mib`、`cpu_millicores`、`disk_bytes`、`pids` 必须等于节点容量上限，但 `heavy_slots` 和 `preview_slots` 允许小于等于节点上限。全等判断会把用户调小过的槽位强行重置回最大值。

**涉及文件**：
- [modules/delivery/deployment_prepare.py](../../modules/delivery/deployment_prepare.py)

**修改步骤**：
1. 在 `modules/delivery/deployment_prepare.py` 中新增辅助函数 `_can_reuse_resources(prev_resources, target) -> bool`，直接调用 `check_plan_resources(prev_resources, target)` 并捕获 `TaskBoundaryError`，合法返回 `True`、否则返回 `False`（保证复用条件与预检规则完全同源，不会放宽四项硬上限）。
2. 将 `prepare_deployment()` 中计算 `resources` 的表达式改为：优先使用 `request.resources`；其次在 `prev_config is not None and _can_reuse_resources(prev_config.resources, target)` 时沿用 `prev_config.resources`；其余情况回退到 `target.capacity`。

**定向验证**：
- 构造环境历史配置：四项硬配额与节点上限相等，但 `heavy_slots` 或 `preview_slots` 小于节点上限；自动准备新版本计划后，核对生成计划的 `resources` 保持原槽位值不变且 L3 预检通过。
- 再构造四项硬配额之一小于节点上限的历史配置，验证会自动回退到 `target.capacity` 并通过预检。

---

### 2.6 修复从待办跳转「查看环境」丢失目标环境参数

**原因**：[InboxDeliveryCards.tsx:188](../../apps/desktop/src/components/InboxDeliveryCards.tsx) 调用了 `nav.openDeploy(item.binding_id)`，[navigation.ts](../../apps/desktop/src/lib/navigation.ts) 也已经定义了 `DeployJumpTarget`，但 [App.tsx:222](../../apps/desktop/src/App.tsx) 的实现忽略了 `bindingId` 参数，只切换了页面，没有传递给 `DeployHubPanel`。

**涉及文件**：
- [apps/desktop/src/App.tsx](../../apps/desktop/src/App.tsx)
- [apps/desktop/src/DeployHubPanel.tsx](../../apps/desktop/src/DeployHubPanel.tsx)
- [apps/desktop/src/components/EnvironmentDeployCard.tsx](../../apps/desktop/src/components/EnvironmentDeployCard.tsx)

**修改步骤**：
1. 在 `apps/desktop/src/App.tsx` 中引入 `DeployJumpTarget`，新增状态 `const [deployJump, setDeployJump] = useState<DeployJumpTarget | null>(null)`（在 `scopeKey` 变化时清零），将 `nav.openDeploy` 改为 `bindingId => { setPage("deploy"); setDeployJump({ bindingId, nonce: ++jumpNonce.current }); }`，并将 `jumpTarget={deployJump}` 传给 `DeployHubPanel`。
2. 在 `apps/desktop/src/DeployHubPanel.tsx` 中接收 `jumpTarget`，监听 `jumpTarget?.nonce`，当 `jumpTarget?.bindingId` 存在时定位对应环境卡片元素调用 `scrollIntoView({ behavior: "smooth", block: "start" })`，并维护短暂的 `highlightedBindingId` 状态（约 2.5 秒后自动清除）。
3. 在 `apps/desktop/src/components/EnvironmentDeployCard.tsx` 为外层 `<article>` 加上稳定的 `id={`env-card-${bindingId}`}` 和高亮样式类，让多环境场景下跳转目标清晰可辨。

**定向验证**：
- 绑定 2 个以上环境，在待办卡片点击「查看环境」，确认页面切到「发布与环境」后自动滚动并高亮对应环境卡片。

---

### 2.7 在待审批部署卡片补充代码改动摘要与差异查看入口

**原因**：[inbox_queries.py:209-212](../../modules/sync/inbox_queries.py) 目前生成的 `change_summary` 只包含任务标题、提交短号、服务数和是否有迁移，审批人无法直接看到具体改了哪些功能或文件，也没有一键查看代码差异的入口。

**涉及文件**：
- [packages/contracts/p1/inbox.py](../../packages/contracts/p1/inbox.py)
- [modules/sync/inbox_queries.py](../../modules/sync/inbox_queries.py)
- [apps/desktop/src/components/InboxDeliveryCards.tsx](../../apps/desktop/src/components/InboxDeliveryCards.tsx)
- [apps/desktop/src/components/EnvironmentDeployCard.tsx](../../apps/desktop/src/components/EnvironmentDeployCard.tsx)
- 同步生成物：[packages/contracts/p1/hub-openapi.json](../../packages/contracts/p1/hub-openapi.json)、[apps/desktop/src/agent-contract.generated.ts](../../apps/desktop/src/agent-contract.generated.ts)

**修改步骤**：
1. 在 `packages/contracts/p1/inbox.py` 的 `InboxPendingApproval` 中增加只读摘要字段（均带默认值与长度上限，控制单条数据体积）：
   - `task_goal_summary: str | None = Field(default=None, max_length=256)`（任务目标概述）；
   - `change_highlights: tuple[str, ...] = Field(default=(), max_length=6)`（各开发会话提交候选时记录的交付摘要，经 `safe_context_text()` 过滤，杜绝凭据泄漏）；
   - `changed_paths: tuple[str, ...] = Field(default=(), max_length=32)`（涉及改动范围或修改文件路径列表）。
2. 在 `modules/sync/inbox_queries.py` 的 `_collect_delivery_sections()` 中（纯数据库只读查询，不在 `/inbox` 事务内执行慢速 Git 磁盘扫描）：
   - 读取 `task_declarations` 填充 `task_goal_summary`；
   - 查询该任务成功交付的 `agent_runs.result_json["handoff"]["summary"]`（多 Agent 时按工作项归集），提取精简后的实际改动说明填入 `change_highlights`；
   - 从 `work_items` 的分工范围、已登记工作区变更记录或人工交还变更记录提取去重后的路径填入 `changed_paths`。
3. 同步更新 OpenAPI 与前端契约类型。
4. 在 `apps/desktop/src/components/InboxDeliveryCards.tsx` 的 `ApprovalInboxCard` 和 `apps/desktop/src/components/EnvironmentDeployCard.tsx` 的待审批区块中：
   - 展示 `task_goal_summary`、`change_highlights` 要点列表和 `changed_paths` 路径标签（超过 6 个路径可折叠展开）；
   - 增加「查看代码差异」按钮，点击后跳转到关联任务页（`nav.openTask(item.task_id)`，并可扩展 `TaskAutoSummary` 接收自动展开 Diff 的意图参数）直接查看完整补丁，方便审批人在点击「批准部署」前核对代码。

**定向验证**：
- 运行 `scripts.p1.check_public_contracts` 和 Desktop `npm run build` 确认契约与类型一致。
- 启动页面查看待批准上线卡片，确认展示了真实开发交付摘要、涉及路径，点击「查看代码差异」能直达该任务的 Diff 视图。

---

### 2.8 在环境卡片突出展示部署失败、部分应用与等待清理状态

**原因**：[EnvironmentDeployCard.tsx:66-70](../../apps/desktop/src/components/EnvironmentDeployCard.tsx) 只提取了运行中计划（`awaiting_remote_agent`/`execution_registered`/`needs_reconciliation`）和成功计划（`succeeded`），没有展示 `partially_applied`、`failed_known`、`closeout_pending`、`cancel_requested` 和 `stopped` 状态，用户必须切去“全部历史部署计划”才能发现最近一次部署失败或需要首装清理。

**涉及文件**：
- [apps/desktop/src/components/EnvironmentDeployCard.tsx](../../apps/desktop/src/components/EnvironmentDeployCard.tsx)

**修改步骤**：
1. 在 `EnvironmentDeployCard.tsx` 中，从按创建时间倒序排列的 `envPlans` 里筛出需要关注的异常计划 `attentionPlan`：
   - 状态属于 `partially_applied`、`failed_known`、`closeout_pending`、`cancel_requested`、`stopped`；
   - 优先匹配与 `envObj.operation_id`（当前未结束操作）一致的计划；若无活跃操作，则取最新一条且晚于当前成功部署修订（`p.revision >= currentEnvRevision`）的异常计划。
2. 当存在 `attentionPlan` 时，查询其完整 `Deployment` 详情（复用 `objectPath(projectId, "deployment-plans", attentionPlan.object_id)`）。
3. 在环境卡片头部叠加对应状态徽章（例如「部分应用」「部署失败」「等待首装清理」「已停止待核对」），在卡片正文展示醒目的告警 `Callout`，列出各步骤执行进度（标出失败或 `unknown` 步骤），并提供「查看失败计划并处理」按钮（调用 `nav.openPlan(attentionPlan.object_id)`）。

**定向验证**：
- 模拟一次 `failed_known` 或 `partially_applied` 部署，刷新「发布与环境」，确认对应环境卡片首屏直接显示告警横幅、失败步骤和直达处理入口；再完成一次新的成功部署后，旧失败告警不再抢占展示。

---

## 第三批：修复历史演练脚本与使用说明

### 3.1 修复 `p4_completed_task.py` 的不存在字段引用

**原因**：[p4_completed_task.py:32](../../scripts/p4_completed_task.py) 判断 `current.selected_verification_report_id != report.report_id`，但 [TaskView](../../packages/contracts/p1/task_results.py) 没有 `selected_verification_report_id` 字段，走到未完成任务分支会直接触发 `AttributeError`。

**涉及文件**：
- [scripts/p4_completed_task.py](../../scripts/p4_completed_task.py)

**修改步骤**：
1. 在 `accept_items()` 中，通过 `UnitOfWork(task.pools.control)` 调用 `selected_verification(uow.connection, read_task(uow.connection, tid))` 查询当前任务已选中的验证报告视图。
2. 将第 32 行改为判断 `selected is None or selected.report.report_id != report.report_id`，仅在未选中或选中的不是目标报告时才调用 `verification.accept(...)`。

**定向验证**：
- 针对未完成任务直接执行 `accept_items()`，确认不再抛出 `AttributeError` 且幂等生效。

---

### 3.2 消除 `p4_release.py` 重复提交冲突，保留备份演练切点与完整证据核对

**原因**：`p4_release.py` 本身用于演练 P4 底层能力（构建中途强杀恢复 `P4_INTERRUPT_BUILD=1`、三版连续构建发布、以及第三个任务在备份前停在 `active`、备份后再完成以验证还原补记）。目前它调用 `services.hub-worker.runtime._start_dbos()` 启动 Worker，会把全自动推进处理器全部注册进去，导致三个问题同时发生：
- Worker 自动发起正式验收、合入和发布验证，与脚本里 `p4-verification-*`、`p4-merge`、`p4-runtime` 换幂等键重复提交撞车，报 `validation_operation_pending`、`resource_revision_conflict` 或 `merge_entry_not_actionable`；
- 第三个任务合入后会被 Worker 自动完成，破坏 [p4_release_backup.py](../../scripts/p4_release_backup.py) 和 [p4_release_recovery.py:34](../../scripts/p4_release_recovery.py) 要求备份前保持 `active`、备份后转为 `completed` 的差异断言；
- [p4_release.py:118-123](../../scripts/p4_release.py) 拿到自动生成的 Release 后直接提前 `return`，跳过了 `check_model_requests`、`ArtifactRuntimeObservation`、数据库版本与 `loaded_image_id == artifact.manifest_digest` 的关键核对。

**涉及文件**：
- [services/hub-worker/runtime.py](../../services/hub-worker/runtime.py)
- [scripts/p4_release.py](../../scripts/p4_release.py)

**修改步骤**：
1. 在 `services/hub-worker/runtime.py` 的内部函数 `_start_dbos()` 增加一个仅限内部测试/专项演练调用的布尔参数 `enable_autopilot: bool = True`（生产入口 `run_worker()` 不传或恒为 `True`，**不提供**生产环境变量或命令行开关，不影响线上全自动运行）。当 `enable_autopilot=False` 时，跳过注册 4 组 autopilot handler 和 `autopilot_workflow` 的推进逻辑。
2. 在 `scripts/p4_release.py` 的 `start_worker()` 中调用 `runtime._start_dbos(..., enable_autopilot=False)`，让 P4 专项演练独占验收、合入、发布验证和任务完成的触发时机，彻底消除与 Worker 抢提交的问题，同时完整保留 `integrate=True` 时第三个任务在备份前处于 `active` 的控制点。
3. 清理 `scripts/p4_release.py` 的 `release()` 中提前 `return` 跳过核对的分支：始终完整执行 `check_model_requests`、读取 `release.runtime_verified` 事件校验 `ArtifactRuntimeObservation`、校验 `database_revision`、核对 `manifest.verification_refs` 和每个制品的 `loaded_image_id == artifact.manifest_digest`。

**定向验证**：
- 在 WSL 运行 `p4_release_host.py`（含 `integrate=True` 备份还原路径），核对三份 Release 证据断言全部通过，且 `p4_release_recovery.py` 准确检出第三个任务 `(task_id, "active", "completed")` 并补记成功。

---

### 3.3 调整 `p4_switch_check.py` 停机前的等待条件

**原因**：任务创建后自动启动的 `INITIAL_WORKFLOW` 在 `advance_initial()` 结束时会顺手入队 `task.start_initial`（`workflow.autopilot.v1`）。[p4_switch_check.py:65](../../scripts/p4_switch_check.py) 只等初始工作流变为 `SUCCESS` 就立刻终止 Worker，新入队的自动推进工作流可能还停在 `ENQUEUED`/`PENDING`，导致随后的 `check-switch` 报存在未完成工作流而失败。

**涉及文件**：
- [scripts/p4_switch_check.py](../../scripts/p4_switch_check.py)

**修改步骤**：
1. 在 `run_worker(..., interrupt=False)` 确认主 `workflow_id` 达到 `SUCCESS` 之后、发送 `SIGTERM` 之前，增加一小段排空等待：轮询 `client.list_workflows(status=["PENDING", "ENQUEUED"])`（或查询当前任务关联的 `workflow_bindings`），等待由此触发的自动推进工作流达到终态（`SUCCESS` 或其他终态，因该演练未配置真实模型或工作区，自动推进会快速记为终态退出）后再停止 Worker。
2. 保持 `interrupt=True` 分支不变，仍验证 `PENDING` 状态被强杀后 `check-switch` 必须拦截切换。

**定向验证**：
- 在 WSL 运行 `python -B -m scripts.p4_switch_check`，确认中断拦截、同版恢复后停机检查通过、旧版工作流拒绝启动三段断言全部通过。

---

### 3.4 恢复 `p5_repair_inputs.py` 对普通修复草稿的状态断言

**原因**：[p5_repair_inputs.py:24](../../scripts/p5_repair_inputs.py) 验证的是普通修复接口 `request_repair()` 创建的修复任务（设计上保持 `draft`，由调用方手动启动），但先前适配时改成了 `if view.state == "draft": ... else: assert view.state == "active"`，放宽了原有状态断言。

**涉及文件**：
- [scripts/p5_repair_inputs.py](../../scripts/p5_repair_inputs.py)

**修改步骤**：
1. 恢复 `start_repair()` 中对普通修复草稿的严格断言 `assert view.state == "draft", view.state`，再调用 `task.app.start(...)` 并等待初始工作流完成。
2. 一键修复（`quick_start_repair` 直接进入 `active`）的验证继续保留在 [p6_autopilot_check.py](../../scripts/p6_autopilot_check.py) 中，不与普通修复草稿接口混在一起。

**定向验证**：
- 运行依赖 `p5_repair_inputs.py` 的 P5 修复演练，确认普通修复草稿状态和后续维护分支流程断言全部通过。

---

### 3.5 修正使用说明中的首次部署顺序与 SSH 隧道要求

**原因**：[demo-workflow.md:54](../../docs/development/demo-workflow.md) 把“接入目标机、绑定环境”写在了“自动生成 Release”之后。但 [autopilot_handlers.py:201](../../modules/delivery/autopilot_handlers.py) 只在创建 Release 时为当时已绑定且在线的环境自动准备计划；先出 Release 再绑定环境不会自动补跑，首次体验按文档操作看不到待批准部署卡片。另外，[ssh_tunnel.py:74](../../modules/delivery/ssh_tunnel.py) 要求安装存在 SSH 隧道配置（`login.json`），直接 HTTPS 接入时桌面端「打开已部署应用」无法建立本地转发，但文档未写明该限制。

**涉及文件**：
- [docs/development/demo-workflow.md](../../docs/development/demo-workflow.md)
- 如 [docs/development/p1-desktop.md](../../docs/development/p1-desktop.md) 有同类顺序或访问说明，一并核对同步。

**修改步骤**：
1. 调整 `docs/development/demo-workflow.md` 的操作顺序，将「接入新节点并绑定目标环境」提前到“第 2 节 一次性基础配置”末尾（连接 Hub → 配置模型与代码来源 → 接入目标机并绑定环境 → 提交需求 → 自动打包与预检 → 首页一键批准上线）。
2. 在该节补充说明：如果用户先提交需求生成了 Release、之后才绑定环境，可以在「发布与环境」点击「部署其他版本」手动选定该 Release 生成部署计划并跑完预检。
3. 在「接入新节点」与「打开已部署应用」小节明确写出：推荐采用默认的 SSH 反向隧道方式安装 Remote Agent；若采用直接 HTTPS 接入且未保存 SSH 隧道配置，可以正常完成远端部署，但无法通过桌面端「打开已部署应用」入口打开内置便签窗口。

**定向验证**：
- 通读 `docs/development/demo-workflow.md`，核对文档中的命令、权限名、界面按钮名称与当前代码一致，无断链或过时步骤。

---

## 第四批：最小范围补充验证与实机验收

不重跑无关的全量历史测试，集中完成以下四项验证并如实记录环境、命令和结果。

### 4.1 后端自动化验证补缺（WSL）

在 [scripts/p6_autopilot_check.py](../../scripts/p6_autopilot_check.py)（或独立定向验证脚本）补齐以下三个此前缺失的覆盖点后执行全套检查：
1. **暂停恢复续推**：任务暂停并确认已有排队步骤被记为 `skipped(task_paused)` 后，调用恢复接口，断言产生了新的执行 Run 并推进到最终完成。
2. **人工接管交还续推与暂停解互锁**：验证运行中交还确认后自动继续推进；另验证暂停状态下先确认交还输入成功，再恢复任务继续运行。
3. **真实 L3 自动预检**：拉起真实的本地 `serve_https` 和 `ArtifactStore`，给 Worker 注入 `CLOUDHELM_REMOTE_PORT`、`CLOUDHELM_REMOTE_CA_FILE`、`CLOUDHELM_REMOTE_ARTIFACT_ROOT`，不 mock `inspect_delivery()`，验证自动生成的计划预检为 `ready=True` 且包含真实的 `https` 和 `archive` 通过项。

### 4.2 静态与契约检查（WSL + Windows）

- **WSL**：运行仓库常规后端检查（`scripts.p1.check_public_contracts`、`scripts.p1.check_database`、受影响脚本的编译与定向运行、`git diff --check`），确保 OpenAPI、数据库初装脚本和契约无漂移。
- **Windows**：在 `apps/desktop` 执行 `npm run build` 和 Rust/Tauri 编译检查，确认无 TypeScript 或打包报错。

### 4.3 Windows 原生桌面端首次完整交付实测（Windows + WSL L3）

从空库按更新后的 [demo-workflow.md](../../docs/development/demo-workflow.md) 顺序走一遍真实 L3 流程：
1. 在 WSL 以 `--profile L3` 启动 `demo-full`（确认 Worker 进程已带齐 3 个 L3 环境变量）。
2. 在 Windows 原生 Tauri 窗口连接 Hub，完成模型配置、源码导入、通过 SSH 反向隧道接入目标机并绑定环境，确认节点状态在线。
3. 在首页「待办总览」提交一条需求，提交后关闭桌面端窗口；等待后台跑完开发、真实三镜像构建、四阶段验收、自动合入、发布验证和 L3 自动预检。
4. 重新打开桌面端窗口，核对首页出现待批准上线卡片、改动摘要与差异入口正常、L3 预检全绿且「批准部署」按钮可用。
5. 点击「批准部署」，确认 Remote Agent 真实完成远端部署；在环境卡片点击「打开已部署应用」，在独立 WebView2 窗口中完成一次读写操作确认应用正常。

### 4.4 二次版本升级实测（Windows + WSL L3）

在 4.3 完成后，紧接着再提交第二条小需求（例如修改便签前端文案或新增搜索行为），验证：
1. 后台自动产出第二个 Release，并自动沿用上一版兼容配置和合法资源槽位，生成新的待批准计划且 L3 预检通过。
2. 「发布与环境」的「最新可用 Release」和「部署其他版本」默认选中第二个 Release，没有错选旧版。
3. 批准升级部署并等待成功后，环境卡片绑定到 `r2` 计划，点击「打开已部署应用」正常打开并能看到新版本改动，不会误报“此计划已被后续部署替代”。

---

## 本次明确不做的范围

以下事项已评估无需在本次修复中改动，实施时不要扩大范围：

| 事项 | 决定 | 说明 |
| --- | --- | --- |
| 自动创建人工测试会话 | 不改 | 人工测试需要指定测试人员并按需开启预览环境，保持由人发起 |
| 统一清理全部“请刷新查看”提示 | 不改 | 版本冲突、高级操作和异常核对场景下仍需提示刷新最新状态 |
| 机械拆分超过 300/400 行的文件 | 不改 | 行数只是参考线，本轮仅按缺陷职责最小化修改 |
| 将四项资源硬上限放宽为 `<=` | 不改 | CPU、内存、磁盘、进程数必须匹配节点登记上限，只放开 `heavy_slots` 和 `preview_slots` 复用 |
| 将离线回归脚本全部改为真实 Docker 和真实模型 | 不改 | 离线自动化脚本用于快速回归，真实 Docker/模型/远端部署集中在 4.3～4.4 实测 |
| 目标机后绑定时自动补跑所有历史 Release | 不改 | 通过调整文档顺序和保留「部署其他版本」手动补建入口解决 |

---

## 收尾同步清单

四批任务全部完成后，按仓库规范执行最后核对：
1. 在 [PROJECT_PROGRESS.md](../../PROJECT_PROGRESS.md) 按 `Asia/Shanghai` 日期如实记录本轮修复内容、涉及文件、每项自动验证命令及结果、以及 Windows 原生实测结果（若实机验收暂未执行，如实标注“未执行”及原因）。
2. 同步更新 [PROJECT_PLAN.md](../../PROJECT_PLAN.md) 中第四阶段的完成状态。
3. 运行 `git status` 和 `git diff --check`，确认无密钥、临时文件、构建产物或范围外改动后再提交。
