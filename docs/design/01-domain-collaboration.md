# 01 领域模型与 Agent 协作

> 文档版本：v4.13.0
> 对齐总体设计：v4.13
> 修订日期：2026-12-27
> 状态：设计说明；实际开发进度与验收结果见[项目进度](../../PROJECT_PROGRESS.md)。

每次提交需求，项目入口在创建任务的事务中登记 `delivery_id`、需求来源、目标顺序和策略版本。交付查询从任务、构建、发布和环境记录汇总进度。后续故障关联原部署，修复使用新的交付编号。

[返回文档索引](README.md)。执行恢复规则见 [D02](02-execution-recovery.md)，费用与资源预留见 [D03](03-workspace-build-resources.md)。

## 1. 状态归属与事务范围

系统采用模块化单体架构，业务表与 DBOS 系统表放在同一个 PostgreSQL 数据库的不同 schema 中。每个核心业务对象只允许由所属领域服务修改；DBOS 负责任务队列、检查点、定时和重放，不参与业务规则判断；外部 HTTP API 与 Agent 工具统一走同一套领域命令处理器。

|负责模块|管理的对象与规则|其他模块允许的操作|
|---|---|---|
|`identity`|`User`、`DeviceSession`、`RoleBinding`、`Policy`、`Approval`；应急授权配置的签发与审计|查询当前权限、提交审批请求；目标机应急授权的使用按 D05 执行，不能代替人工审批|
|`projects`|`Project`、仓库来源与导入、项目策略与自动化设置、`deployment_analyses`（只读部署分析）|读取项目基线、策略与源码版本；部署分析独立管理权限与预算，不写 `work_items`|
|`collaboration`|`Task`、`WorkItem`、`Decision`、`ContractRevision`、`Message`、`WaitCondition`、`DependencyLink`、`interface_change_proposals`、`interface_change_notices`|提交带版本号的分配、交付、变更、提案处理、取消和完成命令；只有本模块写 `work_items`|
|`agent_runtime`|`AgentMember`、`AgentSession`、`AgentRun`、`ContextPackage`、`ModelRequestRecord`、模型配置与计费|调度模型请求、读取执行结果；不能凭模型输出直接改部署状态|
|`workspaces`|`Workspace` 写入权与交接（`workspace_handoffs`）、Git 文件视图、`workspace_candidates`（开发候选快照）|按写入权版本读写工作区、提交候选；不负责预览或开发环境生命周期|
|`sandboxes`|`workspace_development_environments`（增量开发环境）、`preview_environments`（候选预览环境）、`preview_authorizations`（预览授权与撤销）|申请与管理隔离开发和预览实例，执行预览访问鉴权与撤销确认|
|`integration`|`IntegrationAttempt`、`MergeQueueEntry`、`AcceptanceSuiteRevision`、`HumanTestSession`、`VerificationReport`、`Review` 及对应 `EvidenceRecord`|提交候选版本和验证记录，按精确版本查询结果；正式验收资产与人工测试见 D03|
|`tool_gateway`|工具调用实时鉴权、参数/路径/配额校验与路由；Hub 侧只读联网工具（`web_search`/`web_fetch`）与 URL 安全/SSRF 校验|在工具执行前核查当前委托、权限和预算，输出只读结果、领域命令或 `Operation`|
|`execution`|`engineering_operations`（工程操作索引）、`ExecutionAttempt`、`resource_pools`、`resource_runners`、`resource_reservations`、`StepExecution` 索引|登记已授权操作，统一按物理宿主机预留资源，查询执行器本地账本并发起取消或核对|
|`delivery`|`ReleaseCandidate`、`BuildRun`、`Release`、`EnvironmentConfigRevision`、`DeploymentPlan`、`Deployment`、`EnvironmentRevision`、环境预授权与远端目标|消费构建与执行记录，维护目标版本、进行中变更与逐服务实际版本；核对后导入本机应急记录|
|`operations`|`ObservedState`、`DriftRecord`、`Incident`、`incident_investigations`（故障调查）、`ProbePolicyRevision`、通知、重启/备份/恢复与紧急修复关联|上报观测状态、执行只读调查、人工确认与处置；需要修改期望状态时调用 `delivery`|
|`workflow`|`WorkflowBinding`、DBOS 接入、`workflow.autopilot.v1` 自动衔接与恢复前检查；队列和检查点归 DBOS|按业务 ID 提交和查询；具体业务工作流由各自领域模块定义|
|`sync`|`Outbox`、`EventLog`、`DispatchEvent`、事件游标与项目收件箱查询|分发和重放业务事件，汇总项目待办，不自行改变业务结论|
|`artifacts`|内容寻址的 OCI 归档与大对象存储、完整性校验、引用索引与延迟清理|按内容摘要写入或只读读取制品与大日志，清理前核对活跃引用|

`BuildRun` 保存构建业务结果，真实进程与步骤状态以执行器本地账本为准，`execution` 模块维护操作索引和汇总。`AgentRun` 表示一轮单次推理执行，带外部副作用的动作一律走 `Operation`。各类 `EvidenceRecord` 由产出模块写入，消费模块按规则检查是否仍然有效。

应用命令处理器在入口先检查当前权限和持久化去重表。需要推进状态时，在一个短事务内校验 `expected_version`，调用所属领域服务写入状态、事件和必要的 Outbox；如需触发工作流，就在同一个事务里通过 `DBOSClient.enqueue_in_transaction` 写入 DBOS 系统表和 `WorkflowBinding`。

如果重复提交同一条已经成功的命令（幂等键和请求内容一致），或查询已完成的 `Task`，按第 2.1 节直接返回原来的结果，不因为版本号已经前进就报冲突。DBOS 系统表只能通过官方 SDK 和迁移流程操作。跨事务的长任务通过持久化结果交接，接收方按 `event_id` 去重并检查版本。等待网络、模型、Git 或容器期间，不能占着数据库事务和行锁。详见 D02。

工作流步骤重试调用领域命令时，必须带上相同的 `command_id` 和请求摘要。哪怕业务事务已经提交、DBOS 检查点还没来得及写入，重试也会命中去重表返回已有结果，不会重复递增业务版本。

不要用“一超时就把所有关联对象全标失败”的方式处理异常。调度租约过期、远端进程状态不明和业务等待核对要分开记；界面可以汇总展示，但点开要能看到具体原因。

### 1.1 应用命令与统一事务上下文

“结束 Run”“接收工具结果”“接管工作区”“批准部署”这类写命令统一放在所属业务模块的 application 层。命令处理器创建 `UnitOfWork`，统一控制单个 SQLAlchemy Connection/Session 的提交与回滚；参与命令的领域服务共用这个事务上下文，不能自己 `commit`、另开连接或借后台任务绕开事务。处理器通过领域接口协调跨模块写入，不跨模块直接改表，也不建大一统的公共编排层。

每条写命令至少携带 `command_id`、调用者身份、资源范围、`request_digest` 和需要的 `expected_version`。命令去重记录、状态更新、业务事件、`WorkflowBinding` 和 DBOS 入队一起提交：同一个幂等键传了不同内容就直接拒绝；事务已提交但响应丢失时，重发原请求会返回上次的结果。异步 SQLAlchemy 与 DBOS 的事务桥接按 D02 执行（普通的 `enqueue_async` 不会加入当前事务）。

以“结束 Run”为例：提交历史位置、写入新工具意图、创建必要的 `Operation`/`WaitCondition`、更新 Run 终态以及入队后续步骤，全部在同一个短事务里完成（只需要受理响应的工具不必建等待条件）。如果所属任务、部署分析或故障调查已经完成或取消，结束原 Run 时只把已经发生的请求和费用记下来，不再发起新工具动作或继续排队。执行器在数据库事务提交后才领任务。文件和制品先原子落盘并校验完整性，数据库事务只记路径引用；事务失败留下的孤立文件按保留策略清理。

统一事务实现必须保证两点：任一参与模块写入或入队失败时整体回滚；事务提交后丢失响应再重发，业务版本只加一次。跨机器的外部动作仍通过 Outbox、稳定操作 ID 和结果查询衔接，`UnitOfWork` 只保证单库事务原子性。

## 2. 业务对象与状态

**部署分析与故障调查脱离 `Task`。** 只读部署分析（`deployment_analyses`，归 `projects`）按 `analysis_id` 保存项目、已登记源码版本、应用目录、分析目标、独立预算、授权命令和诊断报告；故障调查（`incident_investigations`，归 `operations`）按 `incident_id` 绑定故障单、线上实际 `Release`、独立预算和排查结论。两者均不再创建开发 `Task` 或 `WorkItem`。

`agent_sessions` 通过数据库互斥约束三选一绑定业务归属：**开发工作项（`task_id` 与 `work_item_id` 同时非空）**、**部署分析（`analysis_id`）**或**故障调查（`incident_id`）**，仍保持“同一会话同时最多一个活跃 `AgentRun`”的约束。部署分析和故障调查会话只允许调用各自的只读工具，不会启动构建、修改工作区或生成 `Release`。采纳部署建议或确认需要改代码修复故障时，由有权限的用户另行授权新建独立的开发 `Task`。

下文关于最终集成、工作项验收和完成报告的要求适用于开发 `Task`。

|对象|状态枚举与说明|
|---|---|
|`Task`|`draft`、`active`、`paused`、`waiting_input`、`completed`、`failed`、`cancelled`；界面上的 `planning`/`implementing`/`integrating`/`verifying`/`reviewing` 由工作项和验证记录汇总展示|
|`WorkItem`|`pending`、`ready`、`running`、`blocked`、`submitted`、`accepted`、`failed`、`cancelled`；只校验本工作项声明的依赖|
|`DeploymentAnalysis`|归属项目与源码版本（`analysis_id`），独立管理分析状态、只读工具结果、预算与取消，不关联 `Task`|
|`IncidentInvestigation`|归属事故与线上版本（`incident_id`），独立管理调查状态、诊断证据与预算，不关联 `Task`|
|`AgentSession`|`idle`、`queued`、`running`、`waiting`、`paused`、`completed`、`failed`；三选一绑定 `(task_id, work_item_id)` / `analysis_id` / `incident_id`，每轮运行记录另存在 `AgentRun`|
|`AgentRun`|`queued`、`running`、`succeeded`、`failed`、`interrupted`；`succeeded` 只表示本轮推理正常结束，具体结果看 `outcome`（`tool_requests`/`waiting_condition`/`submitted`/`continue_required`）|
|`ReleaseCandidate`|`created`、`policy_check`、`pending_approval`（策略要求时）、`building`、`human_test_pending`（开启人工测试时）、`verified`、`failed`|
|`HumanTestSession`|针对锁定候选版本的可选人工测试，会话状态与测试结论分开存；详见 D03 §2.3|
|`Deployment`|`planned`、`pending_approval`、`queued`、`preflight`、`applying`、`verifying`、`needs_reconciliation`、`succeeded`、`failed`、`partially_applied`、`cancelled`；详见 D04|
|`Incident`|`open`、`investigating`、`action_pending`、`mitigating`、`resolved`、`closed`|

`Task` 的主状态与界面展示阶段分开：多个工作项并行时，界面可以同时显示“正在开发”和“正在验证”，互不阻塞。`paused` 只暂停派发新工作，已经跑起来的操作按 D02 停止或核对，不会直接标成 `cancelled`。

### 2.1 首条链路的 Task 完成条件

`Task` 变成 `completed`，只说明本任务的开发交付和必需验收全部完成，并且最终集成版本有当前有效的验证记录。本节定义完成命令与唯一报告的规则，执行器停止与作废标记见 D02 §7.2 和 §11，不新增 `completing` 状态。

完成前必须满足三个条件：
- 所有必需的 `WorkItem` 都已 `accepted`，交付物和验证记录指向同一份最终集成输入；
- 所有必需检查都已通过，且当前依然有效；
- 如果任务要求人工测试（`human_test="required"`），在线测试和产物核验都要检查指定测试人员对最终候选和当前 `InputSet` 提交的结论。默认只接受 `passed`。建任务时开启 `skip_allowed` 后，也接受有权限的指定测试人员说明理由后提交的 `skipped`。超时、撤权或解除等待都不能代替结论。

每个 `Task` 只能生成一份只读完成报告，记录需求与验收版本、最终集成提交、`InputSet` 及其有效性版本、必需检查与证据引用、完成命令 ID，以及提交时的业务版本和 `control_revision`。报告同时如实记下人工测试是否属于必选项、对应策略版本以及真实的 `passed`/`skipped` 结论（未开启或没结论就原样保留）。任务完成后用户再发起的人工测试不会回头改写这份报告；如果发现问题需要改代码，就新建一条关联的修复 Task。

`complete_task` 命令需要携带幂等键、请求摘要、预期的 `Task` 业务版本、`control_revision` 和输入有效性版本。服务端在每个分支都先校验调用者当前的命令权和报告读取权，再按下面顺序处理：

|请求场景（按判定顺序）|服务端处理方式|
|---|---|
|相同幂等键、相同请求内容重发|直接返回上次的命令结果和原完成报告引用；不重跑验收，也不因为版本号已递增就报版本冲突|
|相同幂等键、请求内容不同|返回幂等冲突，不覆盖原记录|
|新幂等键，但 `Task` 已经是 `completed`|直接返回“已完成”和唯一的原完成报告；不重验、不生成第二份报告，也不推进版本号|
|新幂等键，`Task` 为 `active`|检查下面全部完成条件；全部通过后提交完成|
|新幂等键，`Task` 为 `waiting_input`|当必需的输入和等待都有了有效结论、其余完成条件也全部满足时允许完成，不必为此多跑一轮模型|
|新幂等键，`Task` 为 `draft`/`paused`/`failed`/`cancelled`|拒绝完成，保持原状态，不顺带启动、恢复或重开任务|

这套判定在去重记录和 `Task` 条件更新事务里串行执行。遇到并发冲突时先重读去重表和 `Task` 状态：如果已经 `completed` 就直接返回原报告，只有真正要做新状态转换时才校验预期版本。不要把版本校验前置到去重返回和“已完成”判断之前。

对于尚未完成、状态合法的新命令，先在数据库事务之外按 D02 收集执行器的停止或完成记录；证据没齐就直接返回阻塞列表，不在数据库事务里干等远端执行器。条件齐备后，在一个短事务里完成提交：

1. 核对业务版本、`control_revision`、没有取消请求、输入有效性版本一致，并逐项校验必需工作项、验收记录、集成结果和人工测试策略。如果影响分析还没跑完或证据处于 `needs_review`/`superseded`，直接拒绝并返回阻塞原因。
2. 核对所有可能修改本次交付内容、工作区或完成依据的写 `Operation`。每项都必须满足以下之一：已执行完且影响已核对、已确认安全停止，或已经在执行器本地锁和账本里永久标为“未启动作废”。只要有一项还在跑或结果不明，就阻止完成。
3. 所有可能新增写操作、变更写入权或登记输入失效的命令，都和完成命令竞争同一套 `Task`/输入版本的条件更新。完成事务里会再次核对写操作集合和输入有效性版本，防止事务外刚查完、事务内又冒出新写入。
4. 在同一个短事务内写入唯一的完成报告和命令结果，把 `Task` 更新为 `completed`，业务版本与 `control_revision` 各加 1，记录业务事件，并关闭后续普通调度（不再允许领取工作项、启动新 Run、发新模型请求、发起新工具写入或继续等待唤醒）。

完成、取消和输入失效在同一套版本号上竞争，先提交者生效：输入失效先提交，完成命令失败；完成先提交，后续输入变化只记影响记录并按需建关联任务。任务完成后，已经在跑的 Run 只能把这轮请求记录、费用和工具结果存完，不能再发新动作；清理、费用对账和停止核对按各自独立控制权限继续；独立的 `HumanTestSession`、`Release`、`Deployment` 和 `Incident` 仍走各自生命周期。

主要状态转换命令如下：

|命令|前置条件|执行结果|
|---|---|---|
|`start_task`|`Task` 为 `draft`；目标、需求/验收版本、权限、预算和资源范围明确；版本匹配|状态转为 `active`，登记初始工作项并入队首个 Run（模型和物理资源在各自启动前再校验）|
|`claim_work_item`|`Task` 为 `active` 且无取消请求；`WorkItem` 为 `ready`；依赖有效；领取者有权限且无冲突分配；资源满足|条件更新为 `running` 并建执行引用|
|`submit_result`|来自当前有效尝试，产物存在且输入版本明确|写入只读交付记录，`WorkItem` 转为 `submitted`|
|`accept_result`|验收条件满足，且证据对当前输入有效|`WorkItem` 转为 `accepted`，发出验收事件|
|`request_rework`|验证失败或输入失效，返工范围明确|保留旧交付记录，生成新版本或新工作项重新排队|
|`complete_task`|按本节顺序处理权限、去重和已完成返回；新完成来自 `active` 或满足条件的 `waiting_input`，版本、证据与写操作均通过|同事务生成唯一完成报告、置 `completed`、递增版本和 `control_revision` 并停止后续普通调度|
|`change_requirements`|调用者有权限且 `Task` 版本匹配|新增需求版本，计算受影响项并阻止过期结果继续被采纳|

历史交付记录和“现在是否还有效”分开保存。曾经 `accepted` 的交付不会被抹掉，但上游变了以后它的当前状态会标成 `needs_review` 或 `superseded`。

人工测试通过 `HumanTestSession` 和业务 `WaitCondition` 挂到候选版本上。用户提交结论和解除等待在同一个幂等事务里完成，Agent 不能代填通过或跳过，等待期间不占用活跃 Run。需要返工时，原任务没完成就退回工作项返工，已完成就建关联修复任务。

### 2.2 Task 取消命令与终态判定

本节规定取消归属和进入 `cancelled` 的条件；取消如何向下传播、独立控制流程怎么跑，见 [D02 第 7 节](02-execution-recovery.md#7-超时暂停取消与完成收尾)。

系统不新增 `cancel_requested` 状态，而是通过 `cancel_requested_at`、`cancel_requested_by`、`cancel_reason` 和递增的 `control_revision` 表达取消意图，界面据此显示为“取消处理中”。`cancel_task` 命令至少包含 `command_id`、`request_digest`、`expected_version` 和调用身份信息。去重、鉴权和版本校验在事务内完成，成功登记取消意图时业务版本和 `control_revision` 各加 1。重复提交返回原结果，不能拿旧版本或新命令覆盖已生效的取消。

取消意图落库后，所有普通调度入口（任务/工作项分配、领取、模型请求、工具写入、等待唤醒）都会校验最新 `control_revision` 并停止新动作。还没开始的不再启动，已经开始的在安全点停止或转入核对。停止、查询和核对动作由独立控制流程按 D02 §7.1 执行。

取消范围按对象归属决定：
- 属于本 `Task` 的操作（改代码、构建、测试等）进入停止或核对；
- 本 `Task` 只是引用的共享 `Operation`，只解除引用，不打断别的任务正在用的执行；
- 独立的 `Deployment` 和线上业务服务按部署自己的命令和权限管理，取消 `Task` 不会触发生产停机、回滚或补偿。

同时满足以下五个条件时，`Task` 才进入 `cancelled` 终态：

1. 取消意图已落库，所有普通调度入口都受当前 `control_revision` 约束。
2. 当前 Run 已结束或已失去继续调度的资格，对话历史和请求记录已写进数据库。
3. 本 `Task` 拥有的每个 `Operation` 都已确认未启动、已停止，或已完成且影响已归档。
4. 没有结果不明且可能仍在运行的外部进程；只要执行器账本排不掉这个可能，就保持“取消处理中”继续核对。
5. 已产生的结果和影响都已归档，物理资源预留按 D03 §4 根据真实进程和磁盘状态保留或释放。

费用账本里还没对完账的未知模型费用不会卡住任务进入 `cancelled`，但状态不明的外部进程会卡住。取消后迟到的执行回报只追加进原 `Operation` 历史，不能重启 `Task` 或唤醒等待。`complete_task` 与 `cancel_task` 并发竞争时，在同一 `Task` 版本和 `control_revision` 上先提交者生效：完成先提交，取消请求返回原完成报告；取消先提交，完成命令被拒绝。

## 3. 工作项与分类依赖

`WorkItem` 至少包含 `task_id`、`revision`、目标、`owner_session`、基准 commit、需求与验收版本、可修改路径范围、输入引用、交付要求、依赖列表、预算和截止条件。调度层的可修改路径用于分工，真正写文件时执行器还会单独校验路径安全。

系统通过拆工作项来表达阶段依赖，不做隐式的“依赖满足一半就先跑”。例如拆成接口约定、前端实现、后端实现和集成验证四个工作项：前后端只依赖确认好的接口约定，集成验证依赖双方产物和测试环境。

|依赖类型|必需引用|满足条件|
|---|---|---|
|`contract`|`contract_id`、`revision`、兼容性要求|已生效的接口约定版本|
|`artifact`|生产者、精确产物版本、质量等级|已登记且达到要求质量的产物（不要求整个生产者 Task 完成）|
|`integration`|候选提交与集成输入集合|输入齐备且版本明确|
|`environment`|环境 ID、规格、有效期|当前就绪状态和未过期的租约|

每条依赖记录保存消费方、生产方或外部资源、失效规则和满足依据。`ready` 表示声明的全部依赖都已满足且有效。缺资源标 `blocked`/`waiting_resource`，等消息回复标 `blocked`/`waiting_reply`，原因单独记录。

增改依赖在任务图版本条件更新下执行，并检查环路和重复分配。接口约定修改后，沿依赖链找出受影响项；无法证明向后兼容的标成待复核。模型给出的“兼容”判断只作参考，不能直接消除待复核标记。

## 4. 团队调度与收敛

`AgentMember` 定义项目里的角色、模型配置和工具上限；`AgentSession` 是某个成员在单个 `Task` 工作项、部署分析或故障调查中的长期会话；`AgentRun` 是其中一轮单次执行。不同归属对象的会话默认隔离。协调、开发、验证、审查、部署分析和运维调查共用同一套 PydanticAI Runtime，靠角色提示、输入上下文和工具白名单区分职责。

同一个 `AgentSession` 同时最多只能有一个 `queued` 或 `running` 的活跃 Run，靠数据库部分唯一索引（`uq_agent_runs_active_session`）以及 `session_version` 条件更新保证。一个 Run 对应一个限时 DBOS 工作流：进程崩溃恢复时沿用原 Run；等外部工具、人工确认或依赖结束后再继续，就新建一个 Run 接着原 Session 和已提交的历史往下跑。框架内部的 `run_id` 单独记录，不当作 CloudHelm 的业务 ID。

Run 遇到延迟工具、等待条件、结果提交或单轮限额时，保存本轮结果并正常退出。长耗时工具按第 5.2 节先拿受理响应，只有真的需要等结果时才写 `WaitCondition`；操作在后台自己跑，同一 Session 可以继续做不依赖这个结果的其他工作。触及限额时记为 `continue_required`，由当前权限和剩余预算决定要不要排下一轮，绝不把残缺输出当成正常交付。

协调 Agent 只负责提任务拆分、依赖调整、分配和返工建议，由领域服务校验并写库。独立验证角色读取正式验收资产和候选代码，审查角色只读候选代码。部署分析与运维角色做只读分析和提方案，真正变更由确定性执行器在获批后跑。

团队人数按实际能并行的工作量、沟通开销和预算定，不为用不上的角色建空闲会话。连续返工、互相死等、或者反复沟通却没新进展时，按可配置的阈值自动升级请用户介入，并记下触发原因。

### 4.1 角色职责与能力范围

每个 `AgentMember` 绑定模型配置和版本化角色指令模板，明确职责、工具范围、输出格式和结束/升级条件。各角色在启动时消费第 6 节的 `ContextPackage`，并在第 7 节的 `ConversationEpoch` 内锁定模型、模板和工具包版本。运行时配置与源码入口见[Agent 运行时说明](../development/agent-runtime.md)；产品内置角色配置和开发仓库用的本地代理配置分开管理。

下表是各角色的**能力上限**。运行时真正能调什么，取决于当前委托用户、所属对象（`task_id` / `analysis_id` / `incident_id`）、资源状态、角色上限和策略的交集，由 `tool_gateway` 每次调用前现查（安全规则见 D05）。模型不能直接跑宿主命令，读到的代码、日志和消息都当作不可信数据。

|角色|职责与主要输入|工具能力上限|输出与结束/升级条件|
|---|---|---|---|
|协调|看目标、需求/验收版本、任务图、接口约定、依赖与反馈，提拆分、分配、交接和返工建议|读获准的任务、依赖和消息；提交协作建议命令，开启联网时可只读检索公开文档；不直接改代码或代审批|输出分工、依赖或返工建议及依据；提交后结束，遇需求不明、冲突或卡住时请用户决定|
|开发|看工作项、需求/约定、仓库规范、代码基线和反馈，定位并修改代码、准备候选版本|在持有写入权的工作区和允许路径内读写文件、跑自测、构建和提交候选；开启联网时可调用 Hub 只读联网工具；不能改正式验收资产|输出代码差异、检查结果、候选引用和遗留问题；提交候选后结束，遇权限、输入、预算或执行阻塞时交接|
|验证|看锁定候选与 `InputSet`、正式验收版本、环境和执行结果，独立验证|只读候选与验收资产，提交获准的验证操作并读结果；不能改候选、断言或跳过规则|输出绑定输入、环境与方法的验证报告及通过/跳过/失败明细；完成后结束，遇资产缺失或结果不明时升级|
|审查|看锁定代码差异、相关源码、需求/约定及构建和验证记录，独立审质量与风险|只读候选和证据，提交审查意见；不能改候选，也不能代替人工审批|输出带位置、理由和证据的评审意见及未覆盖范围；提交后结束，证据不足或需人工拍板时升级|
|部署分析|看已登记源码提交、Compose 与项目描述及目标摘要，评估部署方案与缺项|只读源码材料、预检 Compose 草稿、查询获准目标摘要与操作结果；开启联网时可查公开文档；无写文件或部署权|输出结构化部署建议与文件依据；完成后结束，采纳文件建议须另行授权创建开发 `Task`|
|运维调查|看线上实际版本、`Incident`、限额日志、指标、事件与历史记录，查原因并提方案|查限额观测数据与历史部署记录，按策略提交诊断建议；无宿主 shell、修改线上配置或本机应急权|输出区分事实、推断、未知项和建议的排查报告；提交后由运维规则决定重启、回滚、拉分支修复或转人工|

部署审批、人工测试结论和工作区接管/交还由有权限的用户完成，Agent 不能代填。审查 Agent 的意见只是建议，不能冒充人工 `Review.approved`。各角色按任务与业务场景按需启用：简单开发任务启用单开发会话与独立验证/审查；复杂需求启用协调角色与多开发会话并行协作；项目导入与线上排障分别启用独立的只读部署分析与运维调查会话。

### 4.2 开发循环与交接流程

开发过程直接复用现有的 `Task`/`WorkItem`、`AgentSession`/`AgentRun`、`Message`、`WaitCondition`，不另建第二套状态机：

1. 读懂目标、工作项、需求与验收版本、接口约定、代码基线、可写路径和未决问题；缺少信息或有冲突就直接提问，不瞎猜。
2. 在获准工作区里看仓库规范、目录和调用链，定改动方案；只读工具单轮最多并发 8 个调用，写入、沙箱执行与等待工具单独发起。
3. 直接调用同步单文件编辑工具（`workspace_create_file`/`workspace_apply_patch`/`workspace_delete_file`）修改文件，服务端自动核对工作区状态与实时可写范围并原子落盘，返回变更行数和最新摘要，失败时带回脱敏现场线索（如补丁失配块与邻近行、路径越界与受保护区分）；不能靠改低正式验收资产凑通过。
4. 在隔离开发容器内跑改动相关的自测、静态检查或常用调试命令（含 `env`、`sh -c` 等，仍保持断网、非 root、无密钥与资源限额）。纯源码改动自动增量同步进已就绪开发容器，无需重建；依赖、镜像或服务拓扑变动时按提示刷新环境。构建、环境准备和候选冻结继续走异步操作并配合 `await_operation`，读真实日志、退出码和产物。
5. 根据失败日志或评审意见修改并重跑受影响的检查；结果不明时先按原 `operation_id` 查询，不盲目重跑。
6. 提交锁定的候选版本和 `InputSet`，交给独立验证和审查；需要返工就退回开发。最后由项目合并队列生成最终集成提交，按 D03 做完整构建、验证和审查。

遇到人工决策、人工接管、撤权、预算用完、连续无进展或结果不明时，记清原因和相关引用后结束本轮交接。任务是否完成最终仍由第 2.1 节的 `complete_task` 检查决定，不看模型的文字声明。

### 4.3 多 Agent 接口变更提案

多人并行开发期间，如果某个开发项发现需要修改跨模块公共接口、数据结构或调整可写路径，可以走增量接口变更提案，不必推翻整份分工重来。相关数据由 `collaboration` 模块的 `interface_change_proposals`（状态 `open`/`reviewing`/`approved`/`rejected`/`escalated`/`superseded`）和 `interface_change_notices`（状态 `pending`/`delivered`/`acknowledged`，影响类型 `modify`/`recheck`/`unchanged`）维护。

流转规则如下：

1. **提交与按需等待**：活跃开发项调用 `proposal_submit`（按 `proposal_key` 幂等去重）提交结构化变更说明、期望新增的可写路径或路径转移请求以及受影响同事列表；需要等结果才能继续时调用 `proposal_await` 挂起，随时可用 `proposal_list` 查看提案列表。
2. **协调者轻量复核**：提案落库后，系统通过 `task.review_interface_proposal` 排队启动一轮 `coordinator`（`named-coordinator-r3`）复核。协调者查看任务进度、提案内容，必要时用 `peer_diff` 查看同事已提交候选的代码改动，输出 `approved`、`rejected` 或 `human_decision_required` 结论。
3. **增量更新与唤醒**：批准结论在任务锁事务内生效：更新共享 `contract` 并递增 `contract_revision`，按 `path_grants`/`path_transfers` 更新受影响工作项的 `writable_globs`（校验两两不重叠且不越出项目允许范围），只清空受影响项的过期候选，向 `interface_change_notices` 写入变更通知，并唤醒等待该提案或需要按新接口调整（`modify`/`recheck`）的开发会话；未受影响的开发项保留原产出。
4. **冲突升级人工处理**：如果路径转移命中原开发者已经修改过的文件（`interface_proposal_written_path_conflict`），或者协调者认为存在破坏性需求分歧，提案自动转为 `escalated` 等待人工决定。有权限的用户通过 `GET /api/tasks/{task_id}/interface-proposals` 查看提案，并调用 `POST /api/tasks/{task_id}/interface-proposals/{proposal_id}/resolve` 提交最终处理结果。

## 5. 消息、收件箱与等待

`Message` 正文只读，包含 `message_id`、发送者、接收范围、`task_id`、`conversation_id`、`correlation_id`、时间戳和工程引用。消息类型有 `question`/`answer`、`change_proposal`、`blocker`/`unblock`、`review_feedback`、`handoff`、`decision_notice`；发一条消息本身不代表审批通过或依赖已满足。

每个接收方 Session 维护 `InboxDelivery`，按 `message_id + recipient_session` 唯一，依次记 `queued`、`delivered`、`processed`。业务处理和 `processed` 标记在同一个事务里提交；如果处理时派发了外部 `Operation`，`processed` 只代表消息已经受理。

`WaitCondition` 存在业务表里，记 `wait_id`、`owner_session`/`work_item`、`condition_revision`、等待的回复/操作/依赖引用、超时时间、升级规则和 `resolved`/`closed` 状态。等待不绑定长期存活的 DBOS `workflow_id`，外部事件直接路由到业务对象或 Session。

### 5.1 可靠交接与续接

1. Run 结束时在单个短事务里存好消息历史位置、更新 Run 状态并释放 Session 的活跃占用；只有当所属业务对象仍允许继续调度时，才允许同时提交新工具意图、`Operation` 和 `WaitCondition`。
2. 写入等待条件时顺便检查回复或结果是不是已经到了；如果已经到了且任务仍可推进，就在同一个事务里创建续接请求并入队 DBOS。外部操作也从这个事务可靠触发，不能先发外部动作再补写库。
3. 新消息、工具结果、审批结论或依赖变化在业务事务里更新状态并重算关联的 `WaitCondition`；条件满足、Session 空闲且 `Task` 版本和 `control_revision` 仍允许时，建唯一续接请求、新 Run 和 `WorkflowBinding` 并同事务入队。跨事务或外部系统通知走 Outbox + 稳定 `event_id`。
4. 续接请求按 `session_id + continuation_revision` 去重。如果 Session 正有活跃 Run，只记个待处理标记不建第二个 Run；活跃 Run 在安全点读取新消息，结束事务时再复查一次。
5. 新 Run 启动时加载已提交的会话历史和匹配原 tool-call ID 的工具结果，再重新校验权限、任务状态、依赖和预算。重复通知返回原续接记录，不会重跑副作用。
6. 超时检查靠 DBOS 定时短批次扫描，回调按 `wait_id + condition_revision` 去重。补偿任务只补推漏掉的续接，不另写通用调度器。

延迟工具请求和结果用 PydanticAI 的 `DeferredToolRequests` 和 `DeferredToolResults` 承载。同一批次必须收齐每个工具要求的结果再继续：`submit_operation` 要的是受理响应，`await_operation` 要的是最终执行结果。`unknown` 结果不能伪装成成功或失败喂给模型。普通消息可以攒着处理，撤权、暂停、取消走高优先控制通道。

长期的人工等待和依赖等待不占活跃 Run 或常驻编排工作流。DBOS 定时扫描走单独的 `maintenance` 队列，不挤占模型槽和工程执行槽。任务暂停期间只收信不唤醒，恢复时在事务里复核再入队；动态等待链和静态依赖图都要检环；等待超时不会自动算同意。

### 5.2 长工具提交与按需等待

长耗时工具分成“提交”和“等待”两个动作：

|动作|返回与落库要求|后续约束|
|---|---|---|
|`submit_operation`|经 Gateway 校验，在事务内创建或复用 `Operation`、绑定输入并入队；返回 `operation_id`、输入摘要、`accepted` 状态及查询/等待引用|`accepted` 只说明请求已受理，不说明已拿到物理资源、已执行完或已产出结果|
|`await_operation`|先按当前权限查状态；已有明确结果就直接返回证据引用，否则在任务仍允许继续时写入 `WaitCondition` 并结束当前 Run|结果到达后按当前任务状态和 `control_revision` 唤醒；`unknown` 保持核对，暂停时不唤醒，已结束的任务不重启|
|`query_operation`|带限额的状态查询，附观测时间|仅用于展示和排障，不能让模型高频轮询代替等待|

提交响应绑定原 tool-call ID，后台操作跑完后不会回写覆盖它。如果提交本身走延迟工具接口，就先结束当前 Run 再带提交响应续接新 Run，不等物理操作跑完。等待动作使用新的 tool-call ID，但仍指向同一个 `Operation`。

Runtime 把短查询、长任务提交和等待屏障拆到不同批次，避免互不依赖的长任务互相拖累。模型发混合批次时返回校验提示让它拆开，不私自截断历史。

下游依赖产物的命令必须传有效的 `EngineeringRef` 或 `EvidenceRecord`，由 Gateway 和领域服务核对归属、版本和质量等级，单凭 `operation_id` 或模型文字不行。反复查没有新变化的状态会计入无进展检测和预算控制。

用户按 D03 §2.2 接管工作区时，系统阻止 Agent 继续写；交还后生成新工作区版本和差异通知，按第 9 节重算依赖与证据有效性，必要时切换 Epoch。

## 6. 启动上下文与实际请求

|记录类型|粒度|只读内容|
|---|---|---|
|`ContextPackage`|每次 `AgentRun` 启动一份|`InputSet`、工作项/分析/调查上下文、需求/验收版本、基线 commit、接口与决策引用、未决问题、起始历史位置、工具与权限/预算快照|
|`ConversationEpoch`|一个 Session 的一段上下文阶段|模型配置、稳定前缀、项目基线、工具包版本、压缩摘要及切换原因|
|`ModelRequestRecord`|每次真实模型 HTTP 请求一份|`run_id`、`epoch_id`、`request_sequence`、输入引用/摘要、历史位置、增量 ID、规则版本、模型商请求 ID 和 `usage`|
|交付记录|每次工程交付一份|`ContextPackage`、相关模型请求或操作、代码与产物、最终验证用的输入版本|

一个 Run 可以有多条 `ModelRequestRecord`。`ContextPackage` 启动后只读，不随运行原地改写。每次发模型请求前先写请求记录，拿到响应和费用后再追加结果，不覆写原始请求。

模型调用放在 `agent_runtime` 与 DBOS 对接的模型步骤里。每次真实请求分配唯一的 `request_record_id`；DBOS 重放命中检查点时直接用旧结果，不重复发起请求。如果模型商已经返回但本地检查点没写上，先查请求记录，查不清就保留未知 usage 并按 D03 预算规则决定是否发新请求，不整轮重跑。`ConversationEpoch`、`AgentRun` 和 DBOS `application_version` 各自独立演进。

上下文里的权限和预算快照只是参考，真正是否允许执行看 `tool_gateway` 和预算服务的实时状态。发请求前先过滤敏感信息，并确认最新规则已送达；如果请求发出途中规则变了，返回结果要标待复核。

需求、验收标准和接口约定保留原文引用，过程日志按需读取，摘要须写清覆盖范围和来源。摘要漏掉关键约束或原引用读不到时，要重新组装上下文。

## 7. 缓存与会话协议

上下文前缀按稳定性从高到低排：平台协议、项目基线、角色指令、初始任务；历史消息和新增量按模型商协议顺序追加。当前时间、剩余预算、队列位置和工作区瞬时状态放在增量消息里，避免破坏前面稳定的前缀。

同一个 `ConversationEpoch` 内锁定模型配置、角色模板和 `ToolBundleRevision`。格式整理只做在还没发过的新消息上，发过的历史保持原样。工具顺序、schema 和模板按稳定顺序组装，权限仍由 `tool_gateway` 每次现查。

会话分开存已提交历史（committed history）和待提交增量（pending delta）。流式响应中断时，半截输出不写入历史；严格保持模型商要求的 tool-call ID 配对结构。工具副作用靠 `Operation` ID 去重，不会因为模型换了个新的 tool-call ID 就重复执行同一业务动作。

规则更新要写明替代了哪个旧版本。不能只靠在末尾加一句低优先级提示去覆盖前面高优先级的旧规则，必要时直接切新 Epoch。一旦撤权导致需要隐藏工具或删敏感内容，立刻切新 Epoch，绝不为保缓存命中留着已撤销的数据。

上下文快满或单轮历史过长时触发确定性语义保留压缩，按 PostgreSQL `jsonb::text` 256 KiB 上限约束折叠早期原子工具块并开新 Epoch（不额外调用模型）。压缩摘要保留当前任务目标、已改文件、近期报错、关键检查发现以及生效约束与未决问题引用。

模型商的缓存能力表要记清核验日期、适用模型、缓存方式、最小缓存长度、有效期、usage 字段映射和计费规则。模型商提供的外部缓存按权限隔离，失效时回退普通请求，撤权后能否删外部缓存如实记录。

`usage` 缺失记 `unknown`，不记 0。只有确认 `total_input` 包含 `cached_input` 时才算命中率，并同时报告统计覆盖率。不跨模型、跨账号或跨厂商假定共享缓存，也不为“给缓存保温”发空请求。

## 8. Agent Runtime 接口与职责分工

平台在 `modules/agent_runtime/` 中集成 PydanticAI（`2.55.0`）与 DBOS（`3.2.0`）：PydanticAI 负责模型消息协议、工具参数校验、结构化输出、流式事件（协议 `agent-stream-r1`）和延迟工具续接；DBOS 通过 Hub Worker 运行单轮推进工作流（`agent_runtime.advance.v1`）；预算拦截、实时鉴权、工具路由和上下文管理由平台层统一控制。选型边界见[Agent 框架复用决策](../decisions/agent-reuse.md)。

|层级|核心职责|输出物|
|---|---|---|
|PydanticAI|模型消息协议、工具参数校验、结构化输出、流式事件|模型响应与通过校验的工具调用请求|
|CloudHelm Runtime（`agent_runtime`）|上下文组装、角色策略、消息注入、请求登记、单轮运行|持久化会话历史、`TurnResult`、输入与请求引用|
|`collaboration`|任务分配、依赖管理、决策、验收与返工|幂等领域命令与业务事件|
|`tool_gateway`|实时权限、路径、参数、配额、预算校验、联网防护与路由|只读查询、领域命令或 `Operation`|
|DBOS|工作流编排、检查点、队列、交接与定时|引擎执行记录与故障恢复|
|Runner / Remote Agent|隔离执行与本地账本|带操作 ID、步骤和版本号的执行结果|

Runtime 入口 `advance_session` 接收 `session_id`、`run_id`、`expected_session_version`、`ContextPackage`/`InputSet` 引用、已提交历史位置、待处理消息和 `DeferredToolResults` 引用。工作流参数里严禁传明文密钥或完整代码仓库，模型密钥只在获准的模型请求步骤里按引用解密。

`TurnResult` 记录 `run_id`、`outcome`（`tool_requests`/`waiting_condition`/`submitted`/`continue_required`）、历史增量引用、近期请求引用以及待执行工具、等待条件或交付结果。单次返回只带有限条请求引用，完整清单去请求账本查。

带副作用的工具和长耗时任务全部走 `tool_gateway` 建 `Operation`，按第 5.2 节拆开提交和等待；需要暂停续接时用 `ExternalToolset` 或同类延迟工具接口。纯只读查询走查询步骤，协作更新走领域命令。PydanticAI 自带的工具批准回调只是交互机制，不代表 CloudHelm 的正式人工审批；禁止模型通过框架内置本地 workspace、shell 或外部 MCP 绕过 `tool_gateway`。

各角色使用的工具协议版本统一去除阶段前缀，定义在 `packages/contracts/agent/turns.py`：

- **开发角色（`named-r6`）**：包含 28 个基础开发工具（只读浏览、同步单文件编辑、开发环境管理、沙箱自测/调试、Compose 预检、依赖查看、候选与构建、以及按项目策略开放的只读联网工具 `web_search`/`web_fetch`），保存多 Agent 分工后自动增加 8 个协作工具（`message_send`、`message_inbox`、`message_process`、`message_await`、`peer_diff`、`proposal_submit`、`proposal_await`、`proposal_list`），共 36 个。单轮最多并发 8 个只读工具调用，写操作、沙箱执行与等待工具单独调用；单文件编辑由服务端自动核对工作区状态与实时可写范围并同步落盘；沙箱执行（`sandbox.exec`）放宽了常用测试与调试命令（含 `env`、`sh -c` 等），纯源码改动自动增量同步进现有开发容器，开发与构建容器始终保持断网、非 root、无密钥和资源限额。自测结果仅作开发线索（`developer_self_check_only`），正式验收另行执行；临时加人时原会话下一轮读取新的可写文件和同事列表，工具协议版本保持不变。
- **协调角色（`named-coordinator-r3`）**：包含 7 个只读工具（`task_read`、`code_list_files`、`code_read_file`、`code_search`、`code_repo_map`、`proposal_list`、`peer_diff`）与 2 个可选联网工具（`web_search`、`web_fetch`），共 9 个；负责初始分工、接口变更提案轻量复核与返工建议，保存初始分工或处理升级提案由有权限的用户或获准策略提交。
- **部署分析角色（`deployment-tools-r2`）**：在独立 `analysis_id` 会话下只读读取过滤后的源码材料、预检 Compose 草稿、查询获准目标摘要和操作结果；项目开启联网且具备 `web.read` 时可使用只读联网工具。
- **运维调查角色（`operations-tools-r2`）**：在独立 `incident_id` 会话下只读读取故障上下文、线上生效版本、限额日志、指标与历史部署记录，输出诊断建议。
- **审查角色（`named-review-r1`）**：只读任务、候选版本、diff 和已登记的构建与验收记录。
- **验证角色（`named-verify-r1`）**：读任务与候选、执行服务端准备好的验收阶段、查询或归档报告。

同一个 Session 锁定角色和工具协议，换角色要新建 Session。

修改需求时，用户逐项决定修改、保留并复查或不受影响。先核对已发出的写入，再保存新声明、验收方法和输入集，旧记录保留。只有逐次确认不受影响、负责人和分工仍一致的开发项才能沿用原 Run，下一次操作要用最新登记的输入。整项任务的暂停、取消、输入失效或撤权仍适用于所有工作项。

每次真实模型请求前都要先写 `ModelRequestRecord` 并检查预算，参数修复、SDK 自动重试和上下文压缩同样走这一步。编排并发、模型并发和物理资源各自管控；框架并行生成的多个工具调用只算待审请求，不直接拥有并行执行权。单轮 Run 按费用、输出额度和无进展限制控制，不按请求次数硬停（请求次数用于计量和审计）。

## 9. 工程引用、输入集合与证据适用性

平台用一套统一的引用结构串联跨模块对象，各模块仍自己管自己的实体表，不建大而全的全局状态机。初期直接用 PostgreSQL 表、唯一约束和正反向索引实现，不用图数据库。

|结构|核心字段|写入与使用方式|
|---|---|---|
|`EngineeringRef`|`kind`、`object_id`、`revision`，需要时带 `digest`/`digest_algorithm`|由对象所属模块生成；外部引用另加 `authority`，敏感配置只记版本引用|
|`InputSet`|只读 `input_set_id`、规范化引用集合和集合摘要|由发起模块锁定，指向需求、接口约定、源码、构建、配置和环境条件|
|`EvidenceRecord`|`subject_ref`、`input_set_ref`、方法/版本、环境、结果、观测时间和覆盖范围|由验证、构建、交付等产出模块写入只读记录|
|`DependencyLink`|`consumer_ref`、`producer_ref`、`required_quality`、`rule_id`/`rule_version`|由消费模块声明依赖，协作模块维护工作项依赖|
|有效性判断|`evidence_ref`、消费方/`input_set`、`valid`/`needs_review`/`superseded`、规则版本与理由|由消费模块独立判断并记录，不改写原证据|

摘要要标清类型和作用范围，Git commit、镜像摘要和归档摘要绝不混用。每次恢复或收结果时都核对实际 `InputSet`，重放工作流时不能拿变动后的代码去套旧的 `InputSet`。

|输入变化类型|影响范围处理|
|---|---|
|需求、接口约定或正式验收版本变化|沿依赖链传播；能证明兼容的保持 `valid`，其余标 `needs_review`；验收资产规则见 D03 §6.1|
|人工修改并交还写入权|生成新工作区版本，旧 Run 写入立即失效；按代码差异和候选版本重判证据|
|集成提交变化|按源码证据绑定的 commit 和检查范围判断，旧 SHA 报告不能直接套给新 SHA|
|基础镜像、构建参数、锁文件或架构变化|重新评估构建和制品证据；纯源码审查按覆盖范围单独判断|
|环境配置或 secret 版本变化|引用旧输入的未执行部署计划必须重编并重新审批|
|目标环境安全相关状态变化|重新核对部署起始状态；当前部署自身的合法步骤按 D04 推进|

影响传播带稳定的变更 ID 和去重记录。变更事务先递增受影响输入的有效性版本，影响分析跑完前，相关消费者一律保持 `needs_review`。`accept_result`、`complete_task`、建 `Release` 和启动部署都会校验当前有效性版本，不会在异步分析没跑完时拿旧缓存通过。

兼容性结论必须来自版本化规则或正式复核，模型建议不能直接清除失效标记。清理旧数据时要保留还在被 `DependencyLink`、`InputSet`、证据记录和活跃工作流引用的记录；历史上已经 `accepted` 或 `succeeded` 的记录不会因为后来失效而被抹掉。

## 10. 接口与验收范围

对外 API（协议基线 `hub-api-r37`，OpenAPI 定义维护在 `packages/contracts/openapi/hub.json`）提供项目、源码、部署分析、任务、工作项、接口变更提案、会话、消息、决策、上下文和报告等资源，所有写接口都要传 `Idempotency-Key` 和需要的 `expected_version`。协调工具走同一套领域权限校验，不暴露直接改底层表的接口。

核心接口验收覆盖：
- `start_task` 对目标、需求/验收版本、权限、预算和资源范围的校验；
- `claim_work_item` 对任务活跃且无取消请求、依赖有效、唯一分配和资源条件的原子校验；
- `complete_task` 对第 2.1 节来源状态、版本号、交付与验收记录、人工测试结论以及未结束写操作的完整校验；
- 部署分析（`analysis_id`）和故障调查（`incident_id`）独立运行、互不创建 `Task`/`WorkItem` 且权限撤销后立即拦截的校验。

新状态转换必须拒绝过期的 `expected_version`；模拟完成响应丢失后，要分别验证三种重试（同幂等键同内容返回原结果、同幂等键不同内容报错、新幂等键提交已完成任务直接返回原报告且不改版本），所有分支都先验当前权限。同时验证完成命令与输入失效、取消、等待唤醒并发竞争时只有合法结果生效。

任务完成或取消后，要验证所有普通入口（领取工作项、续接 Run、发模型请求、写文件、等待唤醒）都会被拦住；结果不明的写操作会阻止完成；执行器写入永久作废记录后，迟到的消息无法再启动旧操作。取消终态要覆盖未开始、已停止、已完成、有已知影响和状态不明五类场景，确认迟到回报只归档不重启，共享和独立对象按各自归属处理。
