# 01 领域模型与 Agent 协作

> 文档版本：v4.14.0
> 对齐总体设计：v4.14
> 修订日期：2026-12-28
> 状态：设计说明；现行接口基线见[支持矩阵](../acceptance/support-matrix.md#1-当前组件与协议基线)，开发进展见[项目进度](../../PROJECT_PROGRESS.md)。

每次提交需求，项目入口在创建任务的事务中登记 `delivery_id`、需求来源、目标顺序和策略版本；交付查询从任务、构建、发布和环境记录汇总进度。后续故障关联原部署，修复使用新的交付编号。

[返回文档索引](README.md)。执行恢复规则见 [D02](02-execution-recovery.md)，费用与资源预留见 [D03](03-workspace-build-resources.md)。

## 1. 状态归属与事务范围

系统采用模块化单体架构，业务表（`cloudhelm`）与 DBOS 系统表（`dbos`）放在同一个 PostgreSQL 数据库的不同 schema 中。每个核心业务对象只允许由所属领域服务修改；DBOS 负责队列、检查点、定时与重放；外部 HTTP API 与 Agent 工具统一走同一套领域命令处理器。

| 负责模块 | 管理的对象与规则 | 其他模块允许的操作 |
| --- | --- | --- |
| `identity` | `User`、`DeviceSession`、`RoleBinding`、`Policy`、`Approval`、应急授权签发与审计 | 查询当前权限、提交审批请求 |
| `projects` | `Project`、仓库来源与导入、项目策略与自动化设置、`deployment_analyses`（只读部署分析） | 读取项目基线、策略与源码版本；部署分析独立计费，不写 `work_items` |
| `collaboration` | `Task`、`WorkItem`、`Decision`、`ContractRevision`、`WaitCondition`、`DependencyLink` | 提交带版本号的任务启动、工作项推进、变更、取消和完成命令；仅本模块写 `work_items` |
| `agent_runtime` | `AgentMember`、`AgentSession`（主/子会话树）、`AgentRun`、`agent_session_inputs`、`agent_session_turns`、`agent_tool_io`、`ContextPackage`、`ModelRequestRecord`、模型配置与计费 | 驱动步进执行循环、运行中引导/排队、动态子 Agent 编排与费用核算 |
| `workspaces` | `Workspace` 写入权与交接（`workspace_handoffs`）、Git 文件视图、`workspace_candidates` | 按写入权版本读写工作区、提交候选 |
| `sandboxes` | `workspace_development_environments`、`preview_environments`、`preview_authorizations` | 申请与管理隔离开发和预览实例，执行预览鉴权与撤销确认 |
| `integration` | `IntegrationAttempt`、`MergeQueueEntry`、`AcceptanceSuiteRevision`、`HumanTestSession`、`VerificationReport`、`Review` 及对应 `EvidenceRecord` | 提交候选版本和验证记录，按精确版本查询结果 |
| `tool_gateway` | 工具调用实时鉴权、参数/路径/配额校验与路由；Hub 侧只读联网工具（`web_search`/`web_fetch`）与 URL/SSRF 校验 | 执行前核查当前委托、权限和预算，输出只读结果、领域命令或 `Operation` |
| `execution` | `engineering_operations`、`ExecutionAttempt`、`resource_pools`、`resource_runners`、`resource_reservations`、`StepExecution` 索引 | 登记已授权操作，按物理宿主机预留资源，查询执行器账本并发起取消或核对 |
| `delivery` | `ReleaseCandidate`、`BuildRun`、`Release`、`EnvironmentConfigRevision`、`DeploymentPlan`、`Deployment`、`EnvironmentRevision`、环境预授权与远端目标 | 消费构建与执行记录，维护目标版本、进行中变更与逐服务实际版本，核对后导入本机应急记录 |
| `operations` | `ObservedState`、`DriftRecord`、`Incident`、`incident_investigations`、`ProbePolicyRevision`、通知、重启/备份/恢复与紧急修复关联 | 上报观测、执行只读调查、人工确认与处置；修改期望状态时调用 `delivery` |
| `workflow` | `WorkflowBinding`、DBOS 接入、`workflow.autopilot.v1` 自动衔接与恢复前检查 | 按业务 ID 提交和查询；具体业务工作流由各自领域模块定义 |
| `sync` | `Outbox`、`EventLog`、`DispatchEvent`、事件游标与收件箱查询 | 分发和重放业务事件，汇总项目待办 |
| `artifacts` | 内容寻址 OCI 归档与大对象存储、完整性校验、引用索引与延迟清理 | 按内容摘要写入或只读读取制品与大日志，清理前核对活跃引用 |

`BuildRun` 保存构建业务结果，真实进程与步骤状态以执行器本地账本为准，`execution` 维护操作索引和汇总。`AgentRun` 表示单轮推理执行，带外部副作用的动作一律走 `Operation`。各类 `EvidenceRecord` 由产出模块写入，消费模块按规则校验当前有效性。异常时分开记录调度租约过期、远端状态不明和业务等待核对，不统一标失败。

### 1.1 应用命令与统一事务上下文

跨模块写命令放在所属业务模块的 application 层，由命令处理器创建 `UnitOfWork` 统一管理单个 SQLAlchemy 事务的提交与回滚；参与命令的领域服务共用该事务，不各自 `commit` 或跨模块直写他域表。

每条写命令携带 `command_id`、调用者身份、资源范围、`request_digest` 和需要的 `expected_version`。入口先核验当前权限与持久去重表：相同幂等键与请求内容重发直接返回上次结果（不因版本已递增而报冲突）；同键异内容直接拒绝。需要推进状态时，在一个短事务内校验 `expected_version`，写入业务状态、事件、必要的 Outbox、`WorkflowBinding`，并调用 `DBOSClient.enqueue_in_transaction` 入队（详见 [D02 §1.1](02-execution-recovery.md#11-事务入队与可靠交接)）。工作流步骤重试调用领域命令时沿用原 `command_id` 和摘要，防止检查点丢失导致重复递增业务版本。

等待网络、模型、Git 或容器期间严禁占用数据库事务与行锁；文件和制品先原子落盘并校验摘要，事务内只写路径引用。以“结束 Run”为例，提交历史位置、写入新工具意图、创建必要 `Operation`/`WaitCondition`、更新 Run 终态和入队后续步骤均在同一短事务内完成；若所属任务、分析或调查已结束或取消，仅保存已发生的请求与费用，不再派发新动作。

## 2. 业务对象与状态

部署分析（`deployment_analyses`，归 `projects`）按 `analysis_id` 独立管理权限、只读工具、预算与报告；故障调查（`incident_investigations`，归 `operations`）按 `incident_id` 绑定故障单与线上 `Release`，独立管理预算与排查结论。两者均脱离开发 `Task`，不创建开发任务或 `WorkItem`。

`agent_sessions` 通过数据库互斥约束三选一绑定：**开发工作项（`task_id` 与 `work_item_id` 同时非空）**、**部署分析（`analysis_id`）**或**故障调查（`incident_id`）**，均遵守“同一会话同时最多一个活跃 `AgentRun`”。会话通过 `parent_session_id`（自引用外键）和 `session_kind`（`primary`、`subagent_write`、`subagent_readonly`、`specialist`）组成连续会话树，并记录 `title`、`last_activity_at`、流游标与归档水位（`last_stream_seq`、`archived_stream_seq`、`stream_retained_from`），以及最近一次精确请求明细与实时速率指标（`last_context_tokens`、`last_context_window_tokens`、`last_output_tps`、`last_input_tokens`、`last_cached_input_tokens`、`last_cache_write_tokens`、`last_output_tokens`、`last_ttft_ms`、`last_generation_ms`），同时按会话跨 Run 聚合累计 Token 用量，将当前上下文窗口与本会话累计消耗拆开统计。分析与调查会话仅调用只读工具，确需改代码时另行授权创建开发 `Task`。

| 对象 | 状态枚举与说明 |
| --- | --- |
| `Task` | `draft`、`active`、`paused`、`waiting_input`、`completed`、`failed`、`cancelled`；界面展示阶段由工作项、会话与验证记录汇总（主开发会话已回复完毕停在 `waiting_input` 且无活跃 Run 或后台自动推进任务时展示为 `awaiting_reply`「等待回复」） |
| `WorkItem` | `pending`、`ready`、`running`、`blocked`、`submitted`、`accepted`、`failed`、`cancelled`；只校验自身声明的依赖 |
| `DeploymentAnalysis` | 归属项目与源码版本（`analysis_id`），独立管理分析状态、只读工具结果、预算与取消 |
| `IncidentInvestigation` | 归属事故与线上版本（`incident_id`），独立管理调查状态、诊断证据与预算 |
| `AgentSession` | `idle`、`queued`、`running`、`waiting_input`、`waiting_external`、`paused`、`failed`、`completed`；作为对外连续会话树节点，支持自然回复后停在 `waiting_input` 并在同一会话续聊 |
| `AgentRun` | `queued`、`running`、`succeeded`、`failed`、`interrupted`；退回内部记录单次 Worker 调度与计费，退出语义记录在 `outcome` |
| `ReleaseCandidate` | `created`、`policy_check`、`pending_approval`、`building`、`human_test_pending`、`verified`、`failed` |
| `HumanTestSession` | 针对锁定候选版本的可选人工测试，会话状态与测试结论分开存（见 [D03 §2.3](03-workspace-build-resources.md#23-候选预览与人工测试)） |
| `Deployment` | `planned`、`pending_approval`、`queued`、`preflight`、`applying`、`verifying`、`needs_reconciliation`、`succeeded`、`failed`、`partially_applied`、`cancelled`（见 [D04](04-release-deployment.md)） |
| `Incident` | `open`、`investigating`、`action_pending`、`mitigating`、`resolved`、`closed` |

### 2.1 首条链路的 Task 完成条件

`Task` 标记为 `completed` 需同时满足三项条件（不新增 `completing` 状态；执行器停止与作废标记见 [D02 §7.2](02-execution-recovery.md#72-task-完成关闭与在途执行收尾)）：

- 所有必需 `WorkItem` 均已 `accepted`，交付物和验证记录指向同一最终集成输入；
- 所有必需验收检查均已通过且当前依然有效；
- 若策略要求人工测试（`human_test="required"`），在线测试或产物核验已收到指定测试人员针对最终候选和当前 `InputSet` 提交的 `passed` 结论（开启 `skip_allowed` 时，也接受有权限测试人员填写理由提交的 `skipped`）。超时、撤权或仅解除等待均不算通过。

每个 `Task` 生成唯一一份只读完成报告，记录需求与验收版本、最终集成提交、`InputSet` 及有效性版本、必需检查与证据引用、完成命令 ID、提交后的业务版本与 `control_revision`，以及人工测试策略版本与真实结论。任务完成后再发起的人工测试不改写原报告，发现问题另建关联修复任务。

`complete_task` 携带幂等键、请求摘要及预期业务版本、`control_revision` 和输入有效性版本。服务端在每个分支均先校验当前命令权与报告读取权，再在去重与条件更新串行边界内按以下顺序判定（版本校验不前置到去重与已完成分支之前）：

| 请求场景（按判定顺序） | 服务端处理方式 |
| --- | --- |
| 相同幂等键、相同请求内容重发 | 直接返回上次命令结果和原完成报告引用，不重跑验收，也不因版本前进报冲突 |
| 相同幂等键、请求内容不同 | 返回幂等冲突，不覆盖原记录 |
| 新幂等键，且 `Task` 已为 `completed` | 直接返回“已完成”与唯一原报告，不重验、不建第二份报告、不推进版本 |
| 新幂等键，`Task` 为 `active` | 核对全部完成条件后提交 |
| 新幂等键，`Task` 为 `waiting_input` | 当必需输入与等待已有有效结论且其余条件全满足时直接完成，不必多跑一轮模型 |
| 新幂等键，`Task` 为 `draft`/`paused`/`failed`/`cancelled` | 拒绝完成，保持原状态 |

对尚未完成的新命令，先在事务外收集相关写 `Operation` 的结束、安全停止或永久作废证据（缺证据直接返回阻塞列表）；条件齐备后在一个短事务内提交：

1. 核对业务版本、`control_revision`、无取消请求、输入有效性版本一致，逐项核验工作项、验收记录、集成结果和人工测试策略；影响分析未完或证据为 `needs_review`/`superseded` 时拒绝。
2. 复核所有可能影响本次交付、工作区或完成依据的写 `Operation`（所有新增写操作、变更写入权或登记输入失效的命令均与完成事务竞争同一版本条件更新）：每项须已结束并核对影响、已安全停止，或在执行器本地锁与账本中永久标为未启动作废；只要有一项运行中或结果不明即阻断完成。
3. 同事务写入唯一完成报告与命令结果，将 `Task` 置为 `completed`，业务版本与 `control_revision` 各加 1，记录事件并关闭后续普通调度（不再领取工作项、启动新 Run、发新模型请求、发起工具写入或唤醒等待）。

完成、取消与输入失效在同一版本号上竞争，先提交者生效。完成后已在跑的 Run 只可记完本轮请求与费用，不能再发新动作；清理、费用对账与停止核对走独立控制权限；独立的人工测试、`Release`、`Deployment` 与 `Incident` 继续走各自生命周期。

主要状态转换命令：

| 命令 | 前置条件 | 执行结果 |
| --- | --- | --- |
| `start_task` | `Task` 为 `draft`；目标、需求/验收版本、权限、预算与资源范围明确；版本匹配 | 转为 `active`，登记初始工作项并入队首个 Run |
| `claim_work_item` | `Task` 为 `active` 且无取消请求；`WorkItem` 为 `ready`；依赖有效、权限与资源满足 | 条件更新为 `running` 并建执行引用 |
| `submit_result` | 来自当前有效尝试，产物存在且输入版本明确 | 写入只读交付记录，`WorkItem` 转为 `submitted` |
| `accept_result` | 验收条件满足且证据对当前输入有效 | `WorkItem` 转为 `accepted` 并发出验收事件 |
| `request_rework` | 验证失败或输入失效，返工范围明确 | 保留旧交付记录，生成新版本或新工作项重新排队 |
| `complete_task` | 通过本节顺序判定与短事务复核 | 同事务生成唯一报告、置 `completed`、递增版本并关闭普通调度 |
| `change_requirements` | 具权限且 `Task` 版本匹配 | 新增需求版本，重算受影响项并阻止过期结果继续被采纳 |

历史交付记录与“当前是否有效”分开存储：曾经 `accepted` 的记录不抹除，上游变化后标为 `needs_review` 或 `superseded`。人工测试结论提交和解除等待在同一幂等事务完成，Agent 不可代填，等待期间不占活跃 Run。

### 2.2 Task 取消命令与终态判定

取消传播与独立控制流程见 [D02 §7.1](02-execution-recovery.md#71-task-取消传播与独立控制流程)。系统不新增 `cancel_requested` 状态，而是写入 `cancel_requested_at`、`cancel_requested_by`、`cancel_reason` 并递增 `control_revision` 与业务版本（界面显示“取消处理中”）。`cancel_task` 在事务内完成鉴权、去重与版本校验；登记后所有普通调度入口均校验最新 `control_revision` 并拦停新动作。

取消按归属传播：本任务的主会话及其派生的全部子会话会级联停止并释放工作区锁，待处理的 `agent_session_inputs` 同步取消；本任务拥有的操作进入停止或核对；引用的共享 `Operation` 仅解除引用；独立 `Deployment` 与线上服务不受 `Task` 取消影响。同时满足以下五项条件时，`Task` 转为 `cancelled`：

1. 取消意图已落库，普通调度入口均受最新 `control_revision` 约束；
2. 当前 Run 已结束或失去调度资格，对话历史与请求记录已入库；
3. 本任务拥有的所有 `Operation` 均已确认未启动、已停止，或已完成且影响已归档；
4. 不存在结果不明且可能仍在运行的外部进程；
5. 已产生影响已归档，物理资源预留按 [D03 §4](03-workspace-build-resources.md#4-资源预留与组合任务) 依实际状态保留或释放。

待核对的未知模型费用不阻塞进入 `cancelled`，状态不明的外部进程则阻塞进入。取消后迟到的回报只追加存档，不重启任务。`complete_task` 与 `cancel_task` 并发竞争时先提交者生效。

## 3. 工作项与分类依赖

`WorkItem` 记录 `task_id`、`revision`、目标、`owner_session`、基准 commit、需求与验收版本、可写路径范围、输入引用、交付要求、依赖列表、预算和截止条件（调度可写路径用于分工，落盘前由执行器单独校验路径安全）。阶段依赖通过拆工作项表达（例如接口约定 → 前端/后端实现 → 集成验证）：

| 依赖类型 | 必需引用 | 满足条件 |
| --- | --- | --- |
| `contract` | `contract_id`、`revision`、兼容性要求 | 已生效的接口约定版本 |
| `artifact` | 生产者、精确产物版本、质量等级 | 已登记且达标（无需等待整个生产者 Task 完成） |
| `integration` | 候选提交与集成输入集合 | 输入齐备且版本明确 |
| `environment` | 环境 ID、规格、有效期 | 当前就绪且租约未过期 |

增改依赖在任务图版本条件更新下执行并检测环路。接口变更后沿依赖链标出受影响项，无法证明向后兼容的标为 `needs_review`；模型自评“兼容”不能直接消除该标记。

## 4. 连续会话树与动态子 Agent 协作

平台去掉静态单/多 Agent 模式选择（删除 `tasks.collaboration_mode` 与 `projects.default_collaboration_mode`）、只读协调者（`coordinator`）、静态 `WorkPlan`、接口变更提案表（`interface_change_proposals` / `interface_change_notices`）以及旧同事收件箱表（`agent_messages` / `agent_inbox_deliveries`）。

每个开发任务直接从一条主会话（`session_kind="primary"`，`parent_session_id=NULL`）起步。主会话可根据任务复杂度直接修改代码并自测，也可动态派生多个写代码或只读子会话并行推进。`AgentSession` 是对外唯一的一等对话对象，`AgentRun` 退回内部记录单次 Worker 调度与模型计费，前端不再按 Run 割裂“第 1 轮 / 第 2 轮”。

同一 Session 通过数据库部分唯一索引 `uq_agent_runs_active_session` 与 `session_version` 条件更新保证同时最多一个活跃 Run：崩溃恢复沿用原 Run，等待外部条件或用户输入结束后新建 Run 续接原有历史。主会话与子会话都可直接输出自然 Markdown 回复停在 `waiting_input` 状态，无需强行输出结构化交接体；用户发下一条消息时直接在同一 `session_id` 上携带原上下文继续，且允许随时切换模型、推理强度与服务档位（按当次模型配置独立计费）。

### 4.1 会话类型与能力范围

各类会话按 `session_kind` 区分职责与工具上限（运行时说明见[Agent 运行时说明](../development/agent-runtime.md)）。运行时实际权限取当前委托用户、归属对象、资源状态、角色上限与策略的交集，由 `tool_gateway` 每次现查；读取到的代码、日志和网页均视为不可信数据：

| 会话类型与角色 | 职责与主要输入 | 工具能力上限 | 输出与交接条件 |
| --- | --- | --- | --- |
| 主会话开发（`primary`） | 承接任务目标、需求/验收版本、用户实时引导与代码基线，直接编码或编排子 Agent 并行开发 | 在持写权工作区读写、同步文件编辑（支持同轮多文件写及与只读工具混批）、沙箱自测、构建、提交候选、按策略只读联网，以及 6 个子 Agent 编排工具；禁改正式验收资产 | 直接输出 Markdown 回复停在 `waiting_input`，或冻结候选进入集成验收；遇需求歧义直接向用户提问 |
| 写代码子 Agent（`subagent_write`） | 专注主会话分配的子目标与 `writable_globs`，在独立隔离工作区和分支中修改并自测 | 在分配隔离工作区和可写路径内读写、同步文件编辑（支持同轮多文件写及与只读工具混批）与沙箱自测；不可调用 `agent_spawn` 嵌套派生 | 完成后进入 `waiting_input` 并汇报改动文件、核心变更与自测结果，等待主会话 `agent_integrate` 合并或 `agent_send` 补改 |
| 只读子 Agent（`subagent_readonly`） | 并行查阅代码、差异、目录结构与日志，完成大范围调研或独立代码审查 | 共享只读视角读文件、搜索、查差异与结构映射；无写文件权限，不创建写工作区，不可派生子 Agent | 完成后进入 `waiting_input`，输出带精确文件路径与行号的结论供主会话汇总 |
| 验证专员（`specialist` / `verifier`） | 按锁定候选、`InputSet` 和正式验收资产独立验证 | 只读候选与验收资产，提交获准验证操作并查结果；禁改断言或跳过规则 | 输出绑定输入与环境的验证报告及通过/跳过/失败明细 |
| 审查专员（`specialist` / `reviewer`） | 审锁定代码差异、需求/约定与构建验收记录 | 只读候选与证据，提交审查意见（建议性质，不替代人工 `Review.approved`） | 输出带位置与证据的评审意见及未覆盖范围 |
| 部署分析（`specialist` / `deployment_planner`） | 审已登记源码提交、Compose 与项目描述及目标摘要 | 只读源码材料、预检 Compose 草稿、查目标摘要，按策略只读联网；无写文件或部署权 | 输出结构化部署建议与依据；采纳改代码须另授权建开发 `Task` |
| 运维调查（`specialist` / `operator`） | 查线上实际版本、`Incident`、限额日志、指标与部署历史 | 只读观测数据与历史记录，提诊断与处置建议；无宿主 shell、改配置或应急权 | 输出区分事实、推断、未知项与建议的排查报告 |

部署审批、人工测试结论与工作区接管/交还必须由有权限的用户提交，Agent 不可代填。

### 4.2 开发循环与连续会话

开发任务以主会话为核心，采用现代 Coding Harness 节奏推进：

1. 阅读需求目标、仓库 `AGENTS.md`、初始目录概览与相关代码，发现需求歧义直接用自然中文提问并停在 `waiting_input`。
2. 小范围改动由主会话直接调用同步文件编辑工具（`workspace_create_file`/`workspace_apply_patch`/`workspace_delete_file`）修改并原子落盘，服务端自动核对工作区状态与实时可写范围，失败带回脱敏现场线索。单轮最多批量调用 8 个工具，支持纯只读并发、同轮多文件批量写以及「只读 + 写文件」混合批次（通过顺序屏障隔离并发只读并按序落盘写操作），也支持同批多个 `agent_spawn` 按序派生；沙箱执行、候选提交、构建与等待等工具仍须单独调用。
3. 多模块并行开发、大范围调研或独立代码审查时，主会话按需调用 `agent_spawn` 派生子 Agent 并行推进，完成后用 `agent_integrate` 将写代码子 Agent 的改动合并回主工作区。
4. 在隔离开发容器（断网、非 root、无密钥、受 cgroup 限制）运行自测或常用调试命令；纯源码改动自动增量同步进就绪开发容器，依赖或拓扑变动按提示刷新环境。构建、环境准备和候选冻结走异步 `Operation` 并配合 `await_operation`；结果不明先按原 `operation_id` 查询。
5. 自然回复汇报改动、验证结果与下一步并停在 `waiting_input` 等待继续对话；明确交付时调用 `workspace_submit_candidate` 冻结只读候选与 `InputSet`，进入独立验证、审查和合并队列。

### 4.3 动态子 Agent 编排与三方合并

主会话在工具协议 `named-r7` 中直接内置 6 个子 Agent 编排工具，全部经 `tool_gateway` 实时鉴权与配额校验：

| 工具名 | 动作名 | 只读 | 职责与行为 |
| --- | --- | --- | --- |
| `agent_spawn` | `subagent.spawn` | 否 | 派生子会话，指定 `title`、`goal`、`access_mode`（`write_isolated` \| `read_only`）、可选 `writable_globs`、`base_from`（`task_base` \| `parent_current`）及可选模型参数。写代码子 Agent 检出独立隔离工作区和分支（`cloudhelm/subagent/<short_id>`），只读子 Agent 共享只读视角，创建后立刻入队 `models` 并行执行 |
| `agent_send` | `subagent.send` | 否 | 向运行中或停在 `waiting_input` 的子会话发送新消息（支持 `steer` / `queue`），复用同一子会话上下文继续修改或补充调研 |
| `agent_status` | `subagent.status` | 是 | 查询当前任务下全部子会话的状态、当前在跑的工具、改动文件清单与费用消耗 |
| `agent_wait` | `subagent.wait` | 否 | 等待指定子会话集合达到阶段完成（支持 `all` 或 `any`）；未满足时挂起主会话进入 `waiting_external`，满足后由子会话收尾事务自动唤醒并带回结果摘要 |
| `agent_integrate` | `subagent.integrate` | 否 | 将指定 `write_isolated` 子会话的隔离工作区改动用 Git 三方合并回主工作区；无冲突直接落盘并返回改动统计，有冲突返回冲突文件清单与冲突片段交由主会话解决 |
| `agent_cancel` | `subagent.cancel` | 否 | 停止指定子会话当前执行并释放其隔离工作区锁 |

子 Agent 编排受任务总预算与最大并发数约束。子会话完成当前阶段进入 `waiting_input` 时，自动重算父会话关联的等待条件并在满足时唤醒主会话。任务被取消时，主会话及其所有子会话按统一 `control_revision` 级联停止并清理工作区写锁。

## 5. 运行中插话、会话队列与等待

为了支持用户和主会话在 Agent 运行期间随时纠偏或衔接后续要求，平台新增 `cloudhelm.agent_session_inputs` 表与 `cloudhelm.agent_session_turns` 展示归档表，并取消旧的同事 `Message` 与 `InboxDelivery` 机制。`WaitCondition` 继续存在业务表，不绑定常驻 DBOS 工作流。

`agent_session_inputs` 按会话记录每条用户或父会话发来的输入，包含 `mode`（`steer` | `queue`）、`interrupt_streaming`、`content`、`model_override_json` 与 `state`（`pending` | `injected` | `consumed` | `cancelled`）。API 写入、编辑、撤回或转换输入模式时通过 PostgreSQL 频道 `cloudhelm_agent_inputs` 发出实时通知：

- **引导（`steer`）**：在当前工具返回、发起下一次模型请求前，执行引擎拉取待处理的 `steer` 消息，以自然文本 `UserPromptPart` 直接注入当前历史并标为 `injected`，下一次推理立即按新指示调整。若勾选 `interrupt_streaming=true` 且当前没有正在执行的工具，引擎立即中断流式输出，保留已完成历史并带着新引导进入下一步。
- **排队（`queue`）**：允许用户提前写好下一句需求并在发送前编辑、撤回或一键转为 `steer`。当前执行自然停下前，执行引擎原地消费待发 `queue` 消息并在同一会话内连续接着跑；若消息在收尾瞬间才到达，收尾短事务会检测到待发输入并立即再排一次延续执行。

`agent_session_turns` 按 `(session_id, turn_seq)` 顺序持久化对话正文、思考、工具调用引用、用户消息和子 Agent 事件，与发给模型的内部压缩历史彻底分开，确保用户刷新界面或触发历史压缩后仍能查看完整连续对话。

### 5.1 可靠交接与续接

1. Run 结束时在单个短事务提交模型历史位置、写入最新 `agent_session_turns` 与上下文/TPS 指标、更新 Run 状态并释放 Session 活跃占用；仅在业务对象仍允许推进时写入新工具意图、`Operation` 与 `WaitCondition`。
2. 写入等待条件（异步长工具或 `agent_wait`）时同步检查目标结果或子会话是否已就绪；若已就绪或 `agent_session_inputs` 中已有待发消息且允许推进，则同事务建续接请求并入队 DBOS。
3. 异步工具完成、子会话停稳、审批通过或新用户输入到达时，在业务事务内重算等待条件或待发输入；当 Session 空闲（`idle` / `waiting_input` / `waiting_external`）且版本与 `control_revision` 允许时，按 `session_id + continuation_revision` 去重创建唯一续接 Run 与 `WorkflowBinding` 并同事务入队；若 Session 正在运行，则写入 `agent_session_inputs` 并通知活跃步进循环在步间消费。
4. 延迟工具由 PydanticAI 的 `DeferredToolRequests`/`DeferredToolResults` 承载；`unknown` 结果绝不伪装成成功或失败喂给模型。超时检查由 `maintenance` 队列定时短批次扫描，按 `wait_id + condition_revision` 去重，超时不会自动算同意。

### 5.2 长工具提交与按需等待

| 动作 | 返回与落库要求 | 后续约束 |
| --- | --- | --- |
| `submit_operation` | 经 Gateway 校验，事务内创建或复用 `Operation`、绑定输入并入队，返回 `operation_id`、`accepted` 与查询引用 | `accepted` 仅表示受理，需另行等待或核对物理执行结果 |
| `await_operation` | 先查当前状态；已有明确结果直接返回证据引用，否则写 `WaitCondition` 并结束当前 Run | 结果到达后按当前状态与 `control_revision` 唤醒；`unknown` 保持核对 |
| `query_operation` | 带限额状态查询，附观测时间 | 供展示和排障，不替代等待；无进展轮询计入预算与无进展检测 |

提交响应绑定原 tool-call ID 不被覆盖；等待使用新 tool-call ID 指向同一 `Operation`。Runtime 要求将短查询、长任务提交与等待屏障分批发送；下游消费产物须传有效 `EngineeringRef` 或 `EvidenceRecord`。

## 6. 启动上下文与实际请求

| 记录类型 | 粒度 | 核心内容 |
| --- | --- | --- |
| `ContextPackage` | 每轮 `AgentRun` 一份（启动后只读） | `InputSet`、归属上下文、需求/验收版本、基线 commit、接口与决策引用、起始历史位置与权限/预算快照 |
| `ConversationEpoch` | 一个 Session 的一段上下文阶段 | 模型配置、稳定前缀、项目基线、工具包版本、压缩摘要与切换原因 |
| `ModelRequestRecord` | 每次真实模型 HTTP 请求一份 | `run_id`、`epoch_id`、`request_sequence`、输入摘要、历史位置、增量 ID、规则版本、模型商请求 ID 与 `usage` |

每次发模型请求前先写 `ModelRequestRecord` 并实时校验权限与预算（含 SDK 自动重试、参数修复与压缩），拿结果后再追加响应和费用，绝不覆写原请求。上下文内的权限与预算快照仅供参考，真正执行以 `tool_gateway` 和预算服务实时结果为准。

## 7. 缓存与会话协议

稳定缓存前缀按“角色系统提示词 → 仓库 `AGENTS.md` → 初始仓库概览”组织，不放动态时间戳和版本号，维持高 Prompt Cache 命中率。用户的首轮需求、续聊消息、`steer` 引导和 `queue` 排队消息均直接以原生纯文本 `UserPromptPart` 追加进历史，不再套 JSON 信封；仅在人工接管改过代码、返工或子 Agent 返回时在末尾追加简短变更提示。

同一会话允许随时切换模型、推理强度或服务档位，切换模型或撤权导致隐藏工具/移除敏感内容时切换新 `ConversationEpoch`；已提交历史与流式半截输出分离。模型历史落库前先剥离历史 `ModelRequest` 重复携带的 `instructions` 和早期轮次思考签名；当历史接近 `context_window_tokens` 的 80% 或 PostgreSQL `jsonb::text` 4 MiB 上限时，按迟滞余量原地执行确定性语义保留压缩并开新 Epoch（优先裁剪早期超长工具输出以保护 Prompt Cache 前缀，仅仍超限时折叠旧工具调用块并保留目标、已改文件、近期报错与生效约束引用），`agent_session_turns` 中的展示记录不受影响。缺少 `usage` 记 `unknown`，不记 0，不为保缓存发空请求。

## 8. Agent Runtime 集成与工具协议

平台在 `modules/agent_runtime/` 中集成 PydanticAI 与 DBOS（版本见[支持矩阵](../acceptance/support-matrix.md#1-当前组件与协议基线)，选型边界见[Agent 框架复用决策](../decisions/agent-reuse.md)）：PydanticAI 通过 `agent.iter()` 步进循环负责消息协议、工具参数校验、流式事件（`agent-session-stream-r1`）与延迟工具续接；DBOS 通过 `agent_runtime.advance.v1` 驱动执行工作流；上下文装配、步间 `steer`/`queue` 注入、实时鉴权、工具路由和计费由平台控制。工作流参数严禁放明文密钥或完整代码仓库，模型密钥仅在获准请求步骤内按引用解密。

`advance_session` 接收 `session_id`、`run_id`、`expected_session_version`、`ContextPackage`/`InputSet` 引用、历史位置、待处理输入和 `DeferredToolResults` 引用，输出 `TurnResult`（`run_id`、`outcome`、历史增量与近期请求引用）。禁止通过框架内置本地 workspace、shell 或外部 MCP 绕过 `tool_gateway`。

各角色工具协议定义在 `packages/contracts/agent/turns.py` 与 `packages/contracts/agent/tool_protocol.py`：

- **主会话开发角色（`named-r7`）**：覆盖只读浏览、同步文件编辑、开发环境管理、沙箱自测调试、Compose 预检、依赖查看、候选与构建、按策略开放的 `web_search`/`web_fetch`，以及 6 个动态子 Agent 编排工具（`agent_spawn`、`agent_send`、`agent_status`、`agent_wait`、`agent_integrate`、`agent_cancel`）。自测结果标为 `developer_self_check_only`，正式验收另行执行。
- **写代码子 Agent（`named-subagent-write-r1`）**：在独立隔离工作区和指定 `writable_globs` 内调用只读浏览、同步文件编辑与沙箱自测工具，不包含子 Agent 派生或合并工具。
- **只读子 Agent（`named-subagent-readonly-r1`）**：共享只读视角调用代码浏览、搜索、差异与结构映射工具，无文件写入权限。
- **部署分析角色（`deployment-tools-r2`）**：独立 `analysis_id` 会话下只读过滤后的源码材料、预检 Compose 草稿、查询目标摘要与操作结果（开启联网且具 `web.read` 时可用只读联网工具）。
- **运维调查角色（`operations-tools-r2`）**：独立 `incident_id` 会话下只读故障上下文、线上生效版本、限额日志、指标与历史部署记录。
- **审查角色（`named-review-r1`）与验证角色（`named-verify-r1`）**：分别只读任务/候选/差异/构建验收记录，以及执行服务端准备的验收阶段并归档报告。

同一 Session 锁定角色类别与工具协议，换角色新建 Session（同会话内允许切换模型配置）。执行循环按费用、输出额度和无进展限制控制，不按请求次数硬停。

## 9. 工程引用、输入集合与证据有效性

平台以 PostgreSQL 关系表维护统一工程引用结构，各模块保留各自实体表：

| 结构 | 核心字段 | 使用方式 |
| --- | --- | --- |
| `EngineeringRef` | `kind`、`object_id`、`revision`，必要时带 `digest`/`digest_algorithm` | 所属模块生成；外部引用另加 `authority`，密钥只记版本引用 |
| `InputSet` | 只读 `input_set_id`、规范化引用集合与集合摘要 | 发起模块锁定需求、约定、源码、构建、配置与环境条件 |
| `EvidenceRecord` | `subject_ref`、`input_set_ref`、方法/版本、环境、结果、观测时间与覆盖范围 | 产出模块写入只读记录 |
| `DependencyLink` | `consumer_ref`、`producer_ref`、`required_quality`、`rule_id`/`rule_version` | 消费模块声明依赖，协作模块维护工作项依赖 |
| 有效性判断 | `evidence_ref`、消费方/`input_set`、`valid`/`needs_review`/`superseded`、规则版本与理由 | 消费模块独立判定，不改写原证据 |

摘要明确类型与作用范围，Git commit、镜像摘要与归档摘要绝不混用。变更事务先递增受影响输入的有效性版本，影响分析跑完前相关消费者保持 `needs_review`；`accept_result`、`complete_task`、建 `Release` 和启动部署均校验当前有效性版本：

| 输入变化类型 | 影响处理 |
| --- | --- |
| 需求、接口约定或正式验收版本变化 | 沿依赖链传播；可证明兼容的保持 `valid`，其余标 `needs_review`（验收资产见 [D03 §6.1](03-workspace-build-resources.md#61-正式验收资产与结果完整性)） |
| 人工修改并交还写入权 | 生成新工作区版本，旧 Run 写入失效，按差异重判证据 |
| 集成提交变化 | 源码证据按绑定 commit 重判，旧 SHA 报告不套给新 SHA |
| 基础镜像、构建参数、锁文件或架构变化 | 重判构建与制品证据；源码审查按覆盖范围单判 |
| 环境配置、密钥版本或目标安全状态变化 | 引用旧输入的未执行部署计划须重编并重新审批 |

兼容性结论须由版本化规则或正式复核给出，模型建议不能直接消除 `needs_review`。清理旧数据时保留仍被引用与活跃工作流指向的记录。

## 10. 接口与核心验收范围

对外 HTTP API 契约与当前协议版本统一维护在[支持矩阵](../acceptance/support-matrix.md#1-当前组件与协议基线)和 [hub.json](../../packages/contracts/openapi/hub.json)，所有写接口均须携带 `Idempotency-Key` 和所需 `expected_version`。核心验收覆盖：`start_task` 前置校验、`claim_work_item` 原子领取、`complete_task` 三种重试分支（同键同内容返回原结果、同键异内容拒绝、新键提交已完成返回原报告且不改版本）及与取消/输入失效/等待唤醒的并发竞争、任务完成或取消后全普通入口拦停、未知写操作阻塞完成、永久作废拦截迟到消息，以及部署分析（`analysis_id`）和故障调查（`incident_id`）的独立只读隔离与撤权即停。
