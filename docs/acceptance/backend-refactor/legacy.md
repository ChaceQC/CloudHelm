# PRE-02 旧入口清单

按 [PRE-02](../../implementation/backend-refactor/README.md#pre-02) 核对 `dev` 提交 `b1413f7`。文件行号以该提交为准，除 `services/` 和 `apps/` 外，路径均相对 `modules/`。

## 任务启动与交付目标

- **PRE-03**　手动启动从 `services/hub-api/routes_tasks.py` 的 `task_start` 进入 `collaboration/application.py` 的 `TaskApplication.start`。创建项目任务时，`projects/deployment_adoption.py` 的 `create_project_task` 经 `collaboration/project_inputs.py` 的 `create_bound_task` 调用 `start_task_in_uow`。两路已共用 `collaboration/lifecycle_commands.py` 的 `start_task`，保留命令去重和 `workflow/dispatch.py` 的 `bind_and_enqueue`。
- **PRE-03**　`services/hub-worker/runtime.py` 的 `_start_dbos` 注册工作流和处理器。`collaboration/workflows.py` 的 `task_initial` 经 `run_initial`、`run_step` 调用 `advance_initial`，再由 `enqueue_autopilot` 入队 `task.start_initial`。把 `workflow/autopilot.py` 的 `_resolve_subject_for_enqueue`、`_admit_job`、`_check_task_admission` 中的任务判断交回 `collaboration`。检查 `run_autopilot_job` 和 `agent_runtime/autopilot_handlers.py` 的 `handle_start_initial`，避免把启动失败记成 `skipped`。
- **AUTO-01**　`apps/desktop/src/ProjectSettingsPanel.tsx` 通过 `/api/projects/{project_id}/automation-settings` 读写 `projects/tables.py` 的项目默认值。`apps/desktop/src/CreateTaskModal.tsx` 提交项目需求时，Hub 由 `services/hub-api/routes_engineering.py` 的 `project_task` 接收。此处需增加 `delivery_id`、目标顺序和策略版本，环境预授权单独管理。
- **AUTO-01、AUTO-03、QRY-01**　`delivery/autopilot_handlers.py` 的 `handle_release_prepare_deployments` 和 `sync/inbox_queries.py` 的 `_collect_delivery_sections` 在 `default_deployment_binding_ids` 为空时都会遍历全部环境。两处改读本次交付目标，空列表不准备部署。配置待办按未结束的交付查询，避免只看到最新 Release。

## `work_items` 模块外写入

共 5 个模块、12 个文件、14 处写入。[DEV-01](../../implementation/backend-refactor/01-development.md) 将前 12 处改为调用 `collaboration` 的工作项命令。[RUN-03](../../implementation/backend-refactor/02-execution.md) 删除最后两处。

| 文件与写入行 | 所在函数 |
| --- | --- |
| `agent_runtime/task_entry.py:280` | `_prepare_runtime` |
| `agent_runtime/session_delete.py:114` | `delete_agent_session` |
| `agent_runtime/autopilot_handlers.py:834` | `handle_resume_progress` |
| `workspaces/commands.py:146,175` | `_create`、`_accept` |
| `workspaces/receipts.py:238` | `register_workspace_receipt_in_uow` |
| `workspaces/handoff_input.py:64,170` | `reset_returned_work`、`_continue_submissions` |
| `integration/composition.py:130` | `select_composition` |
| `integration/composition_runtime.py:149` | `execute_composition` |
| `integration/autopilot_handlers.py:173` | `_refresh_stale_submitted_dependents` |
| `integration/autopilot_rework.py:559` | `ensure_delivery_config_target` |
| `projects/deployment_analysis.py:96` | `start_analysis` |
| `operations/investigation.py:135` | `start_investigation` |

复查当前工作区可运行 `git grep -n -E '(insert|update|delete)\(work_items\)' -- modules ':(exclude)modules/collaboration'`。DEV-01 后应只剩表末两处，RUN-03 后应无匹配。

## 为非开发操作创建任务

| 旧入口 | 替代工作项 |
| --- | --- |
| 发布验证在 `integration/product_checks.py` 的 `_authorize_execution` 中调用 `_resource_draft`，创建零预算内部草稿。 | RUN-02 按验证操作预留资源，删除 `resource_task_id` 和 `identity/authorization.py` 中按 `release-draft-%` 判断的 `_allow_bound_internal_resource_task`。REL-04 将验证入口移到项目下。 |
| 部署分析由 `start_analysis` 调用 `create_bound_task`，传入 `ANALYSIS_CHECKS` 后标记为内部任务。 | RUN-03 改用 `analysis_id` 关联只读会话，移除 `collaboration/analysis_completion.py` 的专用完成逻辑。 |
| 故障调查由 `start_investigation` 调用同文件的 `_create_investigation`，创建普通 Task，未设置 `is_internal=True`。 | RUN-03 按 `incident_id` 和 `incident.respond` 启动调查，删除 `identity/authorization.py` 的 `_allow_bound_incident_investigation`。 |

部署返工仍需开发任务。RUN-03 让 `delivery/deployment_rework.py` 的 `create_deployment_rework` 通过任务创建命令记录授权，删除 `identity/authorization.py` 中按幂等键前缀判断的 `_allow_bound_deployment_rework_task`。

## 按名字猜构建节点

**RUN-04**　`delivery/target_build.py` 的 `_runner_matches_target` 用安装 ID 的哈希前缀、子串等匹配节点。`resolve_build_runner` 还会选择 `CLOUDHELM_INDEPENDENT_BUILD_RUNNER_ID` 或筛选后唯一的已登记 Runner。改为按项目、目标安装和平台查询绑定，缺失或不唯一时停止构建。

同步检查 `delivery/commands.py` 的 `_accept`、`integration/check_execution.py` 的 `_submit_build`、`delivery/deployment_control.py` 的 `approve_plan` 和 `delivery/deployment_readiness.py` 的部署检查。`services/hub-worker/engineering_remote_build.py` 的 `handles`、`execute_build` 也会选节点，后者在第 217 行另有环境变量回退。

## 各处推断线上版本

| 旧入口 | 替代工作项 |
| --- | --- |
| `delivery/deployment_control.py` 的 `begin_deployment` 在首次许可时就把目标 Release 和配置写入 `environment_bindings`。 | ENV-01 分开记录目标、进行中的操作和已确认生效的计划。`delivery/deployment_application.py` 的 `_environment_view` 展示逐服务核对结果。 |
| `operations/drift.py` 的 `effective_plan_id` 按环境修订号倒查计划，跳过已归档的中断操作。调用点位于 `operations/` 下的 `drift.py:119`、`backups.py:92`、`incidents.py:56`、`investigation_report.py:179`、`repair_live.py:27`、`sampling.py:42`。 | ENV-01 删除该函数，六处统一读取环境模块确认的服务来源。 |
| `operations/queries.py` 的 `incident_detail` 按 `created_at <= opened_at` 选部署记录。 | ENV-01、OPS-02 创建故障单时保存当时的服务来源，详情页分开展示历史和现状。 |
| `operations/restart.py` 的 `current_plan` 按当前修订号找部署。`services/remote-agent/runtime.py` 的 `_current_binding_plan` 为备份和恢复取本机最后一条成功记录。 | ENV-01、ENV-04 按环境核对且获批的服务来源定位容器和卷。 |
