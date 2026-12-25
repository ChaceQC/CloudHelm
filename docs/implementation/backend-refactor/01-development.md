# 开发任务从启动到完成

[返回总计划](README.md)

本篇依据 `830f893` 的代码提出实施顺序，尚未执行。涉及状态归属或接口变化时先评审设计，再按同版组件、空库安装更新实现。每批一起替换调用方和写入点，删除旧入口及仅为旧结构保留的判断。应用层在同一事务内保存受理结果、事件和 DBOS 入队记录，外部操作在事务外执行。

## DEV-01 由 collaboration 统一修改工作项和依赖

前置为 [AUTO-01](00-automation.md#auto-01)。现有[依赖处理](../../../modules/collaboration/work_dependencies.py)已能提交候选和刷新等待项，但其他模块仍直接改 `work_items`。按以下顺序收回写入。

1. 从[任务启动](../../../modules/collaboration/lifecycle_commands.py)整理开发工作项创建和就绪操作。另列[部署分析](../../../modules/projects/deployment_analysis.py)的 `start_analysis` 与[故障调查](../../../modules/operations/investigation.py)的 `start_investigation` 两个会被移除的写入点，留到 RUN-03 随只读会话改造一起删除，不为这两处编写过渡接口。
2. 将[启动 Run](../../../modules/agent_runtime/task_entry.py)、[删除会话](../../../modules/agent_runtime/session_delete.py)、[工作区命令](../../../modules/workspaces/commands.py)、[操作结果登记](../../../modules/workspaces/receipts.py)和[人工交还](../../../modules/workspaces/handoff_input.py)中的直接写表改为调用工作项操作。由任务模块核对当前任务声明、工作项版本和负责人，修改状态并递增版本。
3. 将[组合](../../../modules/integration/composition.py)、[组合结果](../../../modules/integration/composition_runtime.py)、[自动刷新依赖](../../../modules/integration/autopilot_handlers.py)和[返工分配](../../../modules/integration/autopilot_rework.py)的写入一并收回。上游更换候选时，清除下游失效的提交和接受记录，按依赖顺序重新安排工作。
4. 删除 [Agent 恢复处理](../../../modules/agent_runtime/autopilot_handlers.py)直接把首个工作项从 `pending` 改成 `ready` 的语句。启动和恢复共用任务模块的就绪操作，核实当前声明引用后才能派发。遇到已失效的候选结果，只归档实际写入记录，不解锁后续工作。

**定向验收与恢复**　检查开发路径中模块外无工作项写入，RUN-03 完成后再查全部业务路径。模拟 A 更新后 B 仍提交基于旧 A 的候选。B 应等待重新提交，旧组合不能用于验收。写入失败时整笔事务回滚，重新读取工作项和依赖后再决定下一步。

## DEV-02 统一开发工作流和人工接管

前置为 DEV-01。[Agent 自动处理器](../../../modules/agent_runtime/autopilot_handlers.py)既安排开发轮次，又在 `_resume_from_merge_entry` 中选择合并、返工和完成步骤。将决策分别交给任务和集成模块。

1. 沿用 PRE-03 整理的启动入口。将 `handle_after_agent_run`、`handle_resume_progress` 的开发调度移入 collaboration。由同一工作流选择协调、开发、等待或继续，派发前检查权限、预算、控制版本、输入和工作项依赖。删除未使用的 `check_continue_limit` 参数。本计划建议落实项目的 `max_auto_continue_rounds`，0 表示不自动续跑，人工继续后重新计数，正常等待结束不消耗一次续跑。预算耗尽或尚在等待回复时不再派发。
2. 人工和 Agent 提交候选后，由 integration 通过同一入口接收候选并恢复合并尝试。需要返工时返回原因和受影响工作项，由开发工作流派发新一轮。删除集成模块对 Agent 启动函数的调用、全局候选回调及[公共工作流](../../../modules/workflow/autopilot.py)对它的清理。Agent 运行时负责会话与 Run、模型请求、历史、工具调用和费用，返回本轮结果。
3. 串起[暂停与取消](../../../modules/collaboration/control_commands.py)、[操作等待](../../../modules/agent_runtime/operations.py)和[工作区接管](../../../modules/workspaces/handoffs.py)。暂停保留控制版本，停止新派发。接管前确认执行器交出写权，交还后核对差异和输入。恢复时先处理已结束的等待，再选下一轮。取消时递增 `control_revision`，只允许停止、核对和归档。
4. 把 `task_wait_conditions` 的创建和关闭交给任务模块。运行时保存工具调用与等待记录的关联。先登记实际结果。符合续跑条件时，在同一事务中关闭等待、登记后续 Run 并入队。同一会话有活跃 Run 时不再启动另一轮。结果已到但权限、预算或模型配置阻止恢复时，单独展示受阻原因和处理入口，不能继续显示工具未完成。 [模型配置管理](../../../modules/agent_runtime/model_config_application.py)删除配置前核对等待中的依赖，避免结果到达时无法恢复原会话。
5. 在[执行中断处理](../../../modules/agent_runtime/application.py)区分单纯暂停和输入、权限发生变化。单纯暂停记录 `task_paused`，其他原因由对应业务重新核对。[SDK](../../../modules/agent_runtime/sdk.py)保存失败历史前去掉未通过校验的结构化输出及其空请求，保留已完成的真实工具调用与结果。真实写操作未确认时先查询原操作。

**定向验收与恢复**　[旧恢复脚本](../../../scripts/p6_autopilot_resume_check.py)依赖已移除的 `reference-tasks`。由独立验收方使用当前项目任务入口覆盖暂停中收到回复、接管后交还、取消后迟到、截断的 `final_result` 后继续、达到续跑上限五例。验证崩溃恢复沿用原 Run，等待解除后仅新建一个 Run，取消后不再派发。操作结果不明时按原 ID 查询，保留等待。

## DEV-03 绑定开发起点、合入目标和推送提交

前置为 DEV-02。[创建任务](../../../modules/projects/deployment_adoption.py)的 `_check_head` 可将请求提交换成目标分支最新提交，[合并入队](../../../modules/integration/merge_queue.py)还可另选分支。[推送执行](../../../modules/projects/source_push.py)到 Worker 执行时才解析本地分支，排队期间分支可能已前进。

1. 创建任务时分别记录开发起点的源码标识、提交和目录前缀，以及合入目标分支。按选定起点读取描述文件和可写路径。目标变化需更新任务输入，入队直接读取该目标，保留故障修复任务的维护分支限制。
2. [冻结候选](../../../modules/workspaces/candidate_store.py)时绑定父提交、工作区版本、写入权版本和文件清单。组合保留各来源候选及依赖。合入前返工从被退回的候选继续，保留原开发起点以计算完整差异。合入后人测返工从实际受测的集成提交开始，重新生成工作区和候选，保留原记录。
3. [合并落库](../../../modules/integration/merge_execution.py)的 `_finish_apply` 将 `integrated_commit` 和 `attempt_id` 一起交给自动推送。手动推送也在受理时确定提交。请求摘要覆盖提交、仓库和远端分支，执行时复核权限，按该提交推送。

**定向验收与恢复**　复用[通用项目检查](../../../scripts/p1/check_phase2_universal.py)的双分支和多次提交场景。补测推送 A 排队后本地已到 B，远端仍只收到 A。合入前目标前进时新建尝试并重验。推送超时先按操作 ID 查记录并核对远端引用，无法确认就暂停，禁止盲推。 执行网络推送前释放 Git 根目录锁。用两个隔离项目核对一个慢推送不会阻塞另一个项目读取源码。

## DEV-04 串起集成、返工核销与任务完成

前置为 DEV-03。[队首查询](../../../modules/integration/merge_records.py)只排除 `merged` 和 `withdrawn`，[待核对合并](../../../modules/integration/merge_validity.py)只查 `applying`。取消排队任务可能遗留队首。

1. 取消时由 integration 撤回尚未执行的请求。已开始准备或写分支的操作按原尝试核对，确认未合入才撤回，已合入则记录实际提交。队列变更与启动同项目、源码、目标分支的下一项在同一事务内完成。[删除检查](../../../modules/collaboration/delete_commands.py)调用同一个队列查询，仍占队首的冲突条目须先撤回。
2. 将组合冲突、最终检查失败和人测 `changes_requested` 关联到具体候选、来源与责任工作项。[返工处理](../../../modules/collaboration/rework.py)登记问题，达到次数限制后交用户决定。已完成任务收到新反馈时只创建[关联修复草稿](../../../modules/integration/human_test_repairs.py)。从人测会话取受测提交，按验收方式核对报告或构建，避免无报告的任务无法创建修复草稿。
3. 用[核销检查](../../../modules/integration/rework_resolution.py)验证修复候选、新证据和必需的复测结论，再由 `ReworkApplication.resolve` 核销。正式验收绑定本次集成提交和环境，`acceptance_mode=none` 使用已验证的集成构建。策略要求人测时只接受有权限用户提交的通过或允许的跳过。
4. 由开发工作流接手[自动完成](../../../modules/integration/autopilot_completion.py)。有阻塞返工时等待，核销后重新检查，按当前合并尝试选证据、接受工作项并申请完成。相同命令沿用原幂等键和请求摘要。版本或证据变化后按新条件生成新命令，不能复用旧键。[完成命令](../../../modules/collaboration/control_commands.py)在短事务内复核权限、状态、版本、输入、必需证据和未结束写操作，生成唯一只读报告。

**定向验收与恢复**　复用[人测检查](../../../scripts/p1/check_preview_stage_a.py)的通过、跳过与退回场景。补测第二轮返工、旧报告核销、重复完成和取消队首。旧证据应被拒绝，重复完成只返回原报告。合入结果不明时保持队首，核对后再启动下一项。

## DEV-05 分开管理工作区和三类环境

前置为 DEV-04。[预览执行器](../../../services/hub-worker/engineering_previews.py)的 `_dispose_development` 会在停止开发预览时请求销毁开发环境。将访问撤销、运行停止、磁盘回收分别记录。

1. workspaces 只管理文件、写入权、版本与冻结。将[开发环境](../../../modules/workspaces/development_application.py)的准备、运行、暂停和销毁交给工程沙箱。环境内执行命令前核对工作区写入权和环境版本。关闭开发预览只撤销访问，销毁开发环境由开发工作流单独请求，保留工作区文件。
2. [预览管理](../../../modules/workspaces/preview_environments.py)按用途记录借用的开发环境或为候选、人测单独启动的实例。停止时禁止新兑换和请求，断开已有连接，逐个核对代理确认。仅清理本次预览拥有的实例。
3. [正式验收](../../../modules/integration/final_verification.py)按本次构建和预留启动独立实例，结束时通过 `finish_verification_group` 核对停止与磁盘回收。[任务关闭检查](../../../modules/collaboration/engineering_operations.py)汇总各模块未结束的操作。RUN-02 统一处理底层预留与释放。
4. 任务完成和取消共用关闭检查。为现有开发操作查询补上预览撤销、验收实例和未确认清理的查询，返回具体环境、操作 ID 和未完成原因。环境暂停后保留的磁盘仍计入占用，只有实际回收或转入独立保留区后才释放原额度。
5. 按[配置用途](07-deployment-config.md#discover)分开预览、验收和正式环境的输入。调整[预览 Worker](../../../services/hub-worker/engineering_previews.py)的 `_load_binding_records` 和 `_resolve_preview_inputs`，只允许使用获准的测试材料。仓库中的 `preview.env_binding_id` 和启动请求都不能自行决定取用上线凭据。验证新功能时不要求先配置生产环境。

**定向验收与恢复**　复用[开发容器场景](../../../scripts/p1/check_phase1_universal.py)和[预览断连场景](../../../scripts/p1/check_phase2_universal.py)。补测关闭开发预览后仍可编辑、代理失联和验收清理中断。未确认的操作继续阻止任务关闭，重启后按原操作与预留 ID 查询，只继续尚未完成的清理。
