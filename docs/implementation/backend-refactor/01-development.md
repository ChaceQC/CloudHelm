# 开发任务从启动到完成

[返回总计划](README.md) · 前置 [AUTO-01](00-automation.md#auto-01) · 已完成（见[阶段 1 验证记录](../../acceptance/backend-refactor/phase-1.md)）

这一章解决开发主干里的三个核心问题：把 `work_items` 的写入权统一收回 `collaboration`，让 Agent 运行时专注模型和工具调用而不再替业务做流程编排，同时修掉目标分支丢失、暂停恢复失效、失败历史损坏和合并队列堵死这几类真实故障。

## DEV-01 由 `collaboration` 统一修改工作项和依赖

前置 [AUTO-01](00-automation.md#auto-01)。

**现在的问题**

`work_items` 表虽然定义在 `collaboration`，但全仓有 5 个其他模块（12 个文件、14 处）在直接写这张表。改一次状态流转规则要同时翻 6 个模块，部分写入甚至没递增版本号。

**怎么改**

1. 梳理[任务启动](../../../modules/collaboration/lifecycle_commands.py)里的工作项创建和就绪入口。另外两处非开发写入——[部署分析](../../../modules/projects/deployment_analysis.py)的 `start_analysis` 和[故障调查](../../../modules/operations/investigation.py)的 `start_investigation`——留到 `RUN-03` 随只读会话改造直接删掉，不写过渡接口。
2. 把[启动 Run](../../../modules/agent_runtime/task_entry.py)、[删除会话](../../../modules/agent_runtime/session_delete.py)、[工作区命令](../../../modules/workspaces/commands.py)、[工作区结果登记](../../../modules/workspaces/receipts.py)和[人工交还](../../../modules/workspaces/handoff_input.py)里的直接写表 SQL，统一改成调用 `collaboration` 的工作项命令。由任务模块核对当前任务声明、工作项版本和负责人，再改状态并递增版本。
3. 把[组合选择](../../../modules/integration/composition.py)、[组合执行](../../../modules/integration/composition_runtime.py)、[自动刷新依赖](../../../modules/integration/autopilot_handlers.py)和[返工分配](../../../modules/integration/autopilot_rework.py)的直接写表一并收回。上游更换候选时，清掉下游过期的提交和接受记录，按依赖顺序重新安排工作。
4. 删掉原 Agent 恢复处理器（`modules/agent_runtime/autopilot_handlers.py`，已迁入[开发工作流](../../../modules/collaboration/development_workflow.py)）直接把首个工作项从 `pending` 改成 `ready` 的语句。启动和恢复统一走任务模块的就绪命令；基于旧候选迟到的结果只归档记录，不解锁下游。

**怎么验证**

检查开发路径中 `collaboration` 之外不再直接写 `work_items`（等 `RUN-03` 完成后再查全仓）。重点验证：上游 A 更新候选后，下游 B 仍提交基于旧 A 的候选时，B 应等待重做，旧组合不能拿去验收；中途写表失败时整笔事务回滚，重新读出最新状态再决定下一步。

## DEV-02 统一开发工作流、暂停恢复与模型等待

前置 DEV-01。

**现在的问题**

- 流程决策互相越界：原 Agent 自动处理器（`modules/agent_runtime/autopilot_handlers.py`）里的 `_resume_from_merge_entry` 直接管了合并、返工和任务完成，而[集成自动处理器](../../../modules/integration/autopilot_handlers.py)又反过来调内部函数启动开发 Agent。
- 暂停后再点继续没反应：模型生成时暂停任务，[运行中断判断](../../../modules/agent_runtime/application.py)把单纯暂停和权限或输入变化混在一起，统一记成 `agent_result_requires_review`；恢复列表 `_RECOVERABLE_PAUSED_REASONS` 却只认 `task_paused`，结果任务显示进行中，后台没有任何 Agent 在跑。
- `final_result` 失败会永久卡死会话：[SDK](../../../modules/agent_runtime/sdk.py) 在内部重试循环里会裁剪未通过校验的 `final_result`，但异常退出走 `_current_committed()` 时漏了裁剪，留下一条没有返回值的 `final_result` 调用；下一轮恢复时 SDK 不认识这个内部工具，还没发模型请求就报 `deferred_results_required`。
- 开发中途删模型配置卡死等待：[模型配置删除](../../../modules/agent_runtime/model_config_application.py)只查 `queued` 和 `running` 的 Run，没查 `task_wait_conditions`；等构建结果回来时，[等待恢复](../../../modules/agent_runtime/operations.py)撞上已删配置报错，却直接 `except: continue` 吞掉异常，等待记录永远关不掉。
- `max_auto_continue_rounds`（默认 8）只在表和配置接口里读写，后端执行代码一处没查，`check_continue_limit` 也是死参数。

**怎么改**

1. 沿用 [PRE-03](README.md#pre-03) 理顺的启动入口，把 `handle_after_agent_run` 和 `handle_resume_progress` 的开发调度挪进 `collaboration`。由同一个开发工作流决定分工、派发、等待还是继续，派发前统一核对权限、预算、`control_revision`、输入和依赖。删掉无用的 `check_continue_limit` 参数，真正落实项目的 `max_auto_continue_rounds`（0 表示不自动继续，人工点击继续后重新计数，正常等外部操作回来不算一次自动继续）。
2. 人工和 Agent 提交候选后，都交给 `integration` 的同一个入口接手并推进合并；需要返工时把原因和受影响的工作项交回开发工作流派新一轮。删掉集成模块直接调用 Agent 启动函数的代码、全局候选回调以及[公共工作流](../../../modules/workflow/autopilot.py)对它的清理。`agent_runtime` 专注会话、Run、模型调用、历史、工具和费用，只返回本轮执行结果。
3. 串通[暂停与取消](../../../modules/collaboration/control_commands.py)、[操作等待](../../../modules/agent_runtime/operations.py)和[工作区接管](../../../modules/workspaces/handoffs.py)。暂停保留 `control_revision` 并停发新轮次；接管前先确认执行器交出写权，交还后核对差异和输入；恢复时先处理已经结束的等待，再选下一轮；取消则递增 `control_revision`，后续只做停止、核对和归档。
4. `task_wait_conditions` 由任务模块统一创建和关闭，运行时只保存工具调用和等待记录的关联。外部结果回来先登记结果；满足条件就在同一个事务里关闭等待、新建 Run 并入队（同一会话有活跃 Run 时不再重复启动）。如果结果已经回来，但因为权限、预算或模型配置问题暂时恢复不了，要把真实原因和调整入口展现在界面上，不能继续假装工具还没跑完。[模型配置管理](../../../modules/agent_runtime/model_config_application.py)删除配置前同时检查等待中的依赖。
5. 在[执行中断处理](../../../modules/agent_runtime/application.py)里把单纯暂停（记为 `task_paused`）与权限或输入变化拆开处理。[SDK](../../../modules/agent_runtime/sdk.py) 异常退出保存历史前，同样裁掉未通过校验的 `final_result` 调用及空重试请求，保留已经完成的真实工具调用和结果；带副作用的操作结果不明时先查原操作。

**怎么验证**

用当前项目任务入口重点验证五个场景：模型生成中暂停再继续、暂停期间收到工具回复、人工接管修改后交还、任务取消后收到迟到回调、`final_result` 截断或校验失败后继续执行，以及达到自动继续上限后停下。确认崩溃恢复沿用原 Run，等待结束后只新建一个 Run，取消后不再派发新轮次。

## DEV-03 固定开发起点、合入目标分支和推送提交

前置 DEV-02。

**现在的问题**

- [创建任务](../../../modules/projects/deployment_adoption.py)调用 `_check_head` 时传了 `allow_advance=True`，会把用户选的起点提交悄悄替换成目标分支最新头；[任务输入登记](../../../modules/collaboration/project_inputs.py)也没把 `target_branch` 存下来，[合并入队](../../../modules/integration/merge_queue.py)还能另选分支。假设项目默认分支是 `main`，用户选了起点相同的 `dev`，开发验收全通过后，代码最后却会合进 `main` 甚至推到远端。
- 人工测试退回返工时，现在复用原工作区，新候选仍以最初的 `base_commit` 当父提交。比如第一轮把某行配置从 `0` 改成 `1` 并合入，第二轮想改成 `2` 就会和自己上一轮提交冲突；想改回 `0` 甚至会被 Git 忽略，继续保留 `1`。
- [合并落库](../../../modules/integration/merge_execution.py)的 `_finish_apply` 触发自动推送时没传 `integrated_commit`，[推送执行](../../../modules/repositories/push.py)（原 `modules/projects/source_push.py`）到 Worker 运行时才解析本地分支，排队期间分支前进就会多推提交。而且推送全程（最长 120 秒）一直拿着整个 `storage.git_root` 的排他锁，同机其他项目的源码读取和合并全被卡住。

**怎么改**

1. 创建任务时分别保存开发起点（源码 ID、提交和子目录）和合入目标分支，只有用户明确选择跟随最新提交时才自动推进起点。按选定起点读取描述文件和可写范围；合并入队直接读取任务保存的目标分支，保留故障修复任务的维护分支限制。
2. [冻结候选](../../../modules/workspaces/candidate_store.py)时绑定父提交、工作区版本、写入权版本和文件清单。合入前返工接着被退回的候选改，保留原起点计算完整差异；合入后因人工测试返工时，改从实际受测的集成提交新建工作区和候选，旧记录照常保留。
3. `_finish_apply` 把 `integrated_commit` 和 `attempt_id` 一起传给自动推送，手动推送也在受理时锁定提交；请求摘要覆盖提交、仓库和远端分支，执行前复核权限并按该提交推送。执行网络推送之前释放 Git 根目录排他锁，只对本地短操作加锁。

**怎么验证**

复用[通用预览与双分支检查](../../../tests/e2e/universal_preview_proxy.py)的双分支与多次提交场景，并补充验证：推送 A 排队后本地前进到 B，远端只收到 A；合入前目标分支前进时自动新建合并尝试并重验；推送超时先按操作 ID 核对本地记录和远端引用，结果不明就暂停不盲推。用两个隔离项目并发测试，确认一个慢推送不会阻塞另一个项目读源码。

## DEV-04 理顺合并队列、返工解决与任务完成

前置 DEV-03。

**现在的问题**

- [队首查询](../../../modules/integration/merge_records.py)只排除 `merged` 和 `withdrawn`，[待核对合并](../../../modules/integration/merge_validity.py)只查 `applying`（漏了 `preparing`）。取消任务时不撤回队列条目，[删除检查](../../../modules/collaboration/delete_commands.py)查活跃队列又漏了 `conflict`。如果一个处于冲突状态的任务被删掉，它的队列条目就会永远卡在队首，堵住整个分支。
- 返工复测通过后可能触发 `idempotency_digest_conflict`：[任务应用层](../../../modules/collaboration/application.py)会把 409 拒绝结果连同请求摘要（含 `expected_version`）存进命令幂等表，而原[自动完成](../../../modules/collaboration/autopilot_completion.py)生成接受工作项、选报告、完成任务的幂等键时没包含 `task["version"]`。返工解决后任务版本涨了，再用旧键重发就撞上摘要冲突。

**怎么改**

1. 取消任务时由 `integration` 撤回还没开始执行的请求；已经进入 `preparing` 或正在写分支的先按原尝试核对结果，确认没合入再撤回，已合入就记录实际提交。队列变更和启动同项目、同源码、同目标分支的下一项放在同一事务里完成。[删除检查](../../../modules/collaboration/delete_commands.py)复用同一个队列查询，仍占队首的冲突条目必须先撤回。
2. 把组合冲突、最终检查失败和人工测试退回关联到具体候选、来源和责任工作项。[返工处理](../../../modules/collaboration/rework.py)登记返工项，超次数上限后交用户决定。已完成任务收到新反馈时只建[关联修复草稿](../../../modules/integration/human_test_repairs.py)，从人工测试会话取受测提交并按验收方式核对报告或构建，确保没有独立报告的任务也能建修复草稿。
3. 用[返工检查](../../../modules/integration/rework_resolution.py)验证修复候选、新证据和必需的复测结论后，再由 `ReworkApplication.resolve` 解决返工项。正式验收绑定本次集成提交和环境，`acceptance_mode=none` 使用已验证的集成构建；策略要求人工测试时，只接受有权限的用户提交的 `passed` 或允许的 `skipped`。
4. 把[自动完成](../../../modules/collaboration/autopilot_completion.py)交给开发工作流。有阻塞返工项时先等待，返工解决后再重新检查完成条件。相同条件重试复用原幂等键，任务版本或证据变化后按新条件生成新键。[完成命令](../../../modules/collaboration/control_commands.py)在短事务里复核权限、状态、版本、输入、必需证据和未结束的写操作，生成唯一的只读完成报告。

**怎么验证**

复用[多模式预览与人工测试检查](../../../tests/integration/previews/preview_modes_and_review.py)的通过、跳过和退回场景，补充验证第二轮返工、用过期报告解决返工项被拒、重复申请完成只返回原报告、取消或删除队首任务后下一项自动推进。合入结果不明时保持队首，核对后再拉起下一项。

## DEV-05 拆开源码工作区和三类运行环境

前置 DEV-04。

**现在的问题**

- `workspaces` 把源码文件和容器运行环境混在一起管理。[预览执行器](../../../services/hub-worker/engineering_previews.py)的 `_dispose_development` 在停止开发预览时，会直接发 `DisposeWorkspaceDevelopmentRequest` 销毁整个开发环境。
- `_resolve_preview_inputs` 和 `_load_binding_records` 会顺着启动请求或仓库描述里的 `preview.env_binding_id` 直接解密目标环境密钥并注入预览容器，预览可能拿到正式环境的线上凭据。
- [任务关闭检查](../../../modules/collaboration/engineering_operations.py)的 `read_engineering_operation_blockers` 只查工作区、构建、开发环境、接管和 `applying` 合并五类，漏了预览撤销和验收实例清理。

**怎么改**

1. `workspaces` 只管源码文件、写入权、版本和冻结候选。把原 `workspaces/development_application.py` 的开发环境准备、启停和销毁交给工程沙箱（`modules/sandboxes/`）；沙箱内执行命令前仍核对工作区写入权和环境版本。关闭开发预览只撤销访问，不销毁开发环境，更不动工作区文件。
2. 把原 `workspaces/preview_environments.py` 迁入[沙箱预览管理](../../../modules/sandboxes/preview_environments.py)，区分借用的开发环境和为候选、人工测试单独拉起的实例。停止预览时停止新票据兑换、拒绝新请求、断开已有连接并逐个核对代理确认；只清理本次预览自己创建的实例。
3. [正式验收](../../../modules/integration/final_verification.py)按本次构建和预留启动独立实例，结束时通过 `finish_verification_group` 核对停止和磁盘回收，底层预留和释放统一由 `RUN-02` 管理。
4. 任务完成和取消共用关闭检查。在 `read_engineering_operation_blockers` 里补上预览撤销、验收实例和未确认清理三类查询，返回具体环境、操作 ID 和卡住原因。暂停环境后保留的磁盘照算占用，真正回收或移入独立保留区后才释放原额度。
5. 按[配置用途](08-deployment-config.md#discover)把预览、验收和正式环境的输入隔开。改写 `_load_binding_records` 和 `_resolve_preview_inputs`，只允许读取明确获准的测试配置；仓库里的 `preview.env_binding_id` 和启动请求都不能自行调取线上密钥，验证新功能不要求先配生产环境。

**怎么验证**

复用[通用导入与构建检查](../../../tests/e2e/universal_intake_build.py)的开发容器场景和[通用预览与代理检查](../../../tests/e2e/universal_preview_proxy.py)的断连场景，补充验证三件事：关闭开发预览后开发环境仍可编辑代码；代理失联或验收清理中途中断时继续阻止任务关闭，重启后按原操作和预留 ID 继续未完清理；预览请求指向正式环境时拿不到线上凭据。
